# JARVIS implementation roadmap
Updated 2026-12-12

- Initial audit: repository, live API health, hardware and historical evaluation inspected.
- Phase 1: incomplete-plan completion guard; targeted suite 23/23 passed.
- Phase 2: explicit prerequisite tracking, invalid-reference rejection, ready/blocked feedback and retryable failed plan states.
- Phase 3: optional evidence-required steps; task-scoped successful tool outcomes, approval execution evidence and checkpoints after each tool batch. Dependency ordering and one-use evidence guards included.
- Phase 4: pre/post-dispatch batch checkpoints and read-only recovery diagnostics on the authenticated task detail API. Scheduled workflow retries are limited to explicitly reviewed repeatable local read-only tools.
- Next: verify the complete focused suite, reconcile approval continuation across task IDs, and validate startup/restart behavior. Unknown outcomes must be manually reviewed; never automatically replay side effects.
- Later: model latency benchmarks, memory precision and voice tests.
- External agent delegation remains human-directed per INTELLIGENCE_ARCHITECTURE.md. No permission expansion.

- Phase 5: request-local embedding reuse and context-free deterministic small-talk optimization; local model and embedding benchmarks completed. Next: finish focused regression validation, reload through existing desktop tray Quit/start procedure, verify voice/API, then profile multi-step reasoning and routing under real workflows.

- Phase 6: approval continuation now resumes the original root task ID; required-tool evidence is accepted from that task's delegated descendants only. Added regression coverage for approved descendant actions and stable plan identity. Focused suite: 45 passed after this change. Next: controlled tray Quit/start, then verify the reloaded API/voice and run the broader backend suite when RAM headroom is safe.

- Phase 7 (STT, 2026-12-12): researched current Tamil ASR alternatives and installed pinned IndicConformer Tamil int8 ONNX. Hybrid routing now keeps Shruti for Tamil-English code-switching and uses IndicConformer for native-script Tamil; English remains base.en. Added model downloader, local benchmark harness, fallback tests and STT audit. No production restart; real-user WER/CER validation remains pending.

- Phase 8 (TTS, 2026-12-12): downloaded the CC-BY-4.0 Indic Tiny Tamil ONNX model (22.5M parameters; ~91 MB graphs), added a lazy two-thread engine with English-span routing, preferred it before MMS for the default Piper configuration, and retained MMS/Windows fallback. ONNX smoke test: 0.52 s initialisation; 0.59 s synthesis for 2.74 s Tamil audio (RTF 0.21). Focused TTS/Tamil suite: 128 passed. Full backend regression and listening-quality validation remain pending; JARVIS was not restarted.

## Resume checkpoint - 2026-12-15

- Reconnected through the existing AI Commander machine. The production JARVIS API remains healthy; no process restart was performed.
- Installed Indic Tiny Tamil and Indian English ONNX model snapshots. Integrated JARVIS engine selection and synthesis smoke tests passed. Generated audition WAVs are in `training/voice-validation/`.
- Focused voice regression: 146 passed. Direct IndicConformer pure-Tamil synthetic clips decoded correctly; Shruti mixed-speech synthetic test still misheard an English word. Real microphone evaluation remains outstanding.
- Do not change the English default or restart production before the owner auditions the Indian English sample. Existing Piper default is preserved; Tamil selection now prefers installed Indic Tiny, with MMS fallback.
- V6.13 remains unpromoted: 35/48 candidate vs 35/48 control. Candidate gains were authorization (0/3 to 1/3) and net quantity (1/3 to 2/3); regressions were intersection (2/3 to 1/3) and deliverables (2/3 to 1/3). Numeric-chain stayed 0/3. Holdout is template-related synthetic data, not independent.
- Next brain iteration must add independently authored/worded holdouts, target numeric-chain reasoning, preserve intersection and deliverables, and pass the 336-case regression plus an external benchmark before promotion.
- Preserve all existing working-tree changes, backups and training artifacts. Do not reset, clean or overwrite them.

- Phase 9 (Perception Core v1, 2026-12-20): added a low-cost 32x18 grayscale screen-change detector, integrated it with existing permission-gated screen_read, and exposed metadata-only perception status through authenticated /api/status. Full-resolution screenshots are not retained by the perception engine; no background capture loop, OCR persistence, model calls, or permission expansion. Added focused unit tests. Validation is pending because the host remained saturated (100% CPU, ~2.3 GiB free RAM); production was not restarted.
- Phase 9 next: run the isolated perception tests when CPU headroom returns; then add an opt-in adaptive sampler behind the existing screen_access capability, with explicit UI visibility, pause/stop behavior, strict sampling/resource budgets, and no pixel persistence.


### Phase 10 — Backend safety and CI expansion (2026-12-20)
- Hardened PathGuard directory checks with case-folded path components so case variants of protected directories are denied consistently on Windows and other platforms.
- Hardened direct-write protection for .git against case variants.
- Added regression coverage for .SSH read denial and .GIT write denial.
- Added GitHub Actions workflow in PR #3: full backend tests on Python 3.11/3.13, Windows Python 3.13 coverage, compile check, package build, and weekly/on-change runtime dependency audit.
- First dependency audit surfaced setuptools 79.0.1 advisories in the CI environment. Raised the build-system minimum to setuptools 84.1.0 and upgraded audit tooling before rechecking. Follow-up CI result pending.
- Local test execution remains deferred while the development PC is saturated at 100% CPU; GitHub-hosted runners are doing the heavier validation.
- Added Dependabot weekly update configuration for backend Python dependencies, frontend npm dependencies, and GitHub Actions versions; PR #3 contains the shared configuration.
