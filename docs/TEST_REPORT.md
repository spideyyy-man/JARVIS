# JARVIS test report
2026-12-02
- Previous focused suite: 23 passed in 41.36 seconds; compile and git diff checks succeeded.
- Historical evaluation report at the existing JARVIS evaluations/latest.json: 11/11 checks, not rerun in this phase.
- Dependency regression suite: 26 passed in 42.56 seconds, pytest exit 0, Python compilation exit 0, git diff check exit 0. Git reported existing line-ending warnings.
- Full backend, live-model and voice integration tests not run in this phase.

## Phase 3 verification
- Initial evidence suite: 3 passed (8.79s).
- Expanded suite: 45 passed, 1 failed (60.53s). Existing workflow replay misinterpreted outcome trace entries as calls.
- Fixed the trace metadata field to distinguish outcomes from replayable calls. Post-fix targeted rerun: 6 passed (18.77s), including the previously failing workflow regression and all five evidence tests.
- Entire expanded suite has not been rerun after the compatibility fix. Production restart and live-model benchmark remain pending.


## Phase 4 verification
- Initial recovery/evidence/workflow compatibility tests: 10 passed (20.43s).
- Expanded recovery-only tests: 6 passed (1.92s), including uncertain approval and API authentication.
- Larger regression suite: 59 passed, 0 failed (85.74s), pytest exit 0. Compilation and git diff check exit 0; line-ending warnings only. Existing live API health ok=true (old running version). No production restart or full backend/live-model benchmark.


## Phase 5 verification
- Initial query reuse, knowledge, shared memory, evaluation and routing suite: 117 passed in 6.86s.
- Live local model + configured embeddings: 11/11 checks passed (separate saved report).
- Added small-talk regression initially exposed missing offline fallback in the test fixture; fixture corrected to match production provider chain. Combined post-fix suite: 212 passed, 0 failed (85.98s); Python compilation and git diff check passed. The existing production API is healthy, but it has not been reloaded.


## Phase 6 verification (2026-12-10)
- Added regression: a root plan requiring `write_file` survives a delegated child approval, resumes under the same root task ID, and accepts the executed approval as evidence.
- Added isolation regression: an executed approval from an unrelated task cannot satisfy the plan.
- Approval/plan/recovery/agent regression suite: 44 passed in 124.37 seconds; final focused plan/continuation/isolation suite: 28 passed in 109.79 seconds.
- Voice/STT suite: 132 passed in 47.83 seconds.
- Python compilation and the two approval-continuation regression tests passed.
- Production process has not been restarted; new code is staged in the working tree only.

## Phase 7 verification (2026-12-12)
- Researched Tamil ASR options and selected a hybrid: IndicConformer Tamil int8 for native-script-only Tamil, Shruti Tamil for Tamil-English code-switching, and the existing Faster-Whisper base.en path for English.
- Downloaded the pinned IndicConformer ONNX model and tokenizer; SHA-256 checks verified. Direct CPU inference passed on saved audio (0.60–0.83 s for 4.4–5.6 s clips with two threads; peak process RSS 309.4 MB).
- Added lazy ONNX model loading, script-aware routing, safe Shruti fallback, status metadata, a checksum-pinned downloader and a local benchmark harness.
- STT regression suite: 16 passed in 1.56 seconds. Combined voice/STT suite: 162 passed in 54.86 seconds.
- Python compilation passed. Production JARVIS process has not been restarted; changes remain on disk and will activate after the coordinated restart.
- Accuracy WER/CER remains unmeasured because saved transcripts are not human-verified references.


## Voice validation - 2026-12-15

- `tests/test_shruti_stt.py tests/test_indic_tiny_tts.py tests/test_tamil_voice.py tests/test_speak_fast_voice.py -q`: **146 passed in 116.20 seconds**.
- Indic Tiny Tamil and Indian English snapshots installed; integrated JARVIS `make_engines` reported both new engines available. English and Tamil/mixed synthesis produced valid 24 kHz mono WAV files.
- Direct IndicConformer synthetic Tamil smoke: 3 clips, 8.77 s total audio, 2.15 s total decode, median RTF 0.222, peak RSS 298.8 MB.
- Shruti synthetic smoke: 3 clips; first cold decode 14.72 s, later 1.68 s and 0.73 s. Mixed English word recognition was imperfect.
- Full backend suite and live microphone tests not run. No production restart; English default remains unchanged.
