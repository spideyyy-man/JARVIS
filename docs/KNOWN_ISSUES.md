# JARVIS known issues
2026-12-12
- Plan dependencies are opt-in; legacy plans remain compatible.
- Optional required_tool verifies recorded successful execution, not semantic correctness, exact tool arguments, or external effects. Legacy plans and explicitly skipped steps do not require evidence. Prerequisites constrain plan state, not arbitrary tool invocations.
- Batch checkpoints persist up to 200 trace entries; no automatic retry or crash-resume scheduler. Interrupted in-flight tool effects may require manual reconciliation. Do not replay side effects automatically.
- Approval continuation and delegated-plan evidence are now reconciled within the original root task; production restart verification remains pending.
- Existing local model latency varies; full live benchmark and voice end-to-end tests remain outstanding.
- STT now uses a script-based Tamil router: Latin-script English words keep Shruti output; native-script-only Tamil is sent to IndicConformer. Code-switched words written in Tamil script may be misrouted; verify on real speech.
- IndicConformer CTC does not expose Whisper-style confidence in this integration; metadata marks confidence unavailable. If the model errors or returns non-Tamil text, JARVIS keeps Shruti output.
- Source changes not loaded in production until a controlled restart.

- Plan evidence is scoped to the root task and its delegated descendants; unrelated task trees cannot satisfy it. Older evidence may age out of bounded trace storage. Existing trace arguments remain stored as before.

- Phase 4: recovery detection is diagnostic only; absence from a local runtime is not proof that a process is dead. No automatic resume or replay. Older traces are bounded; incomplete nested/continuation tasks require manual reconciliation. Only system_stats, list_processes and disk_usage are currently marked retry_safe. Existing workflows requesting retries for other tools will now run a single attempt. No production restart performed.

- Phase 5: memory retrieval remains synchronous; local embeddings and LLM generation can still block response preparation. Query reuse improves repeated retrieval but cannot fix model generation latency. No cross-turn embedding cache, adaptive reasoning-effort policy, or model replacement implemented.
