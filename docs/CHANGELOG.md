# JARVIS engineering changelog
## 2026-12-02
- Added unfinished_plan_steps to internal task evaluation and mark unfinished plans incomplete.
- Added optional depends_on for earlier plan step numbers; require successful prerequisites before starting or completing a dependent step.
- Return ready_steps and blocked_steps from update_plan. Reject invalid dependencies and reopening completed prerequisites with active/completed dependents.
- Added test_plan_completion.py and test_plan_dependencies.py.
- Preserved existing uncommitted edits via exact source backups. No database schema changes, dependency installs or production restart.

- Phase 3: record tool outcome metadata after every finished batch; count unresolved approval requests as incomplete; require fresh successful tool or executed-approval evidence for opt-in required_tool steps. Guard dependency ordering and prevent evidence reuse. Added test_plan_evidence.py.

- Fixed workflow-replay compatibility by separating outcome_tool metadata from executable tool trace entries. All six post-fix targeted tests passed.

- Phase 4: add batch_started and batch_finished checkpoints, read-only recovery classification and approval-state diagnostics. Introduce retry_safe metadata; only explicitly reviewed local read-only tools qualify for automatic workflow retries (maximum five retries, delay capped at 30 seconds). Added test_task_recovery.py and test_recovery_retry.py. Updated existing test fixtures to opt in to safe retries and distinguish trace metadata from replayable calls.

- Phase 5: reuse one lazily computed query embedding across personal and visible shared-project memory lookups within a turn; preserve ranking and scope filters. Exact deterministic small talk skips memory lookup when fast routing is enabled (or the primary provider is offline). No model settings or dependencies changed.
