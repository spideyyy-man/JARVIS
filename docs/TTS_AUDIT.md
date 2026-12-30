# JARVIS TTS audit

Updated 2026-12-12.

## Current engine order

- English: Piper `en_US-lessac-medium` remains the default. Kokoro remains an explicit optional English choice.
- Tamil: Indic Tiny Tamil ONNX is now preferred when its complete model and ONNX Runtime are available. MMS Tamil remains the fallback, followed by Windows voices where installed.
- Tamil/English mixed replies: Latin spans are sent to the configured English voice and resampled into the Tamil model's 24 kHz output. If no English voice is available, Indic Tiny's own Latin transliteration frontend is used.
- The Indic Tiny model is lazy-loaded on first Tamil synthesis and uses two ONNX intra-op threads; no model is loaded merely by constructing the engine list.

## Model evidence

- Model: `sulabhkatiyar/indic-tiny-tts-tamil`, 22.5 million parameters, female and male voices, 24 kHz mono.
- License: CC-BY-4.0 for the model weights; attribution to the model and AI4Bharat Rasa dataset is required.
- Local ONNX graphs: text encoder 17,687,134 bytes; flow decoder 19,169,253 bytes; vocoder 54,150,036 bytes; manifest downloaded.
- The model card reports 2.05% CER on 100 FLORES-200 Tamil sentences and 4.88% on 299 held-out Rasa sentences. These are the publisher's ASR-based pronunciation measurements, not a local independent evaluation.

## Local benchmark

On this PC, with ONNX Runtime CPU and two threads:

| Metric | Result |
|---|---:|
| ONNX session initialisation | 0.52 s |
| Synthesis | 0.588 s |
| Generated audio | 2.742 s |
| Real-time factor | 0.214 |

This is a single-sentence smoke benchmark, not a statistically robust speed or voice-quality evaluation. Previous MMS Tamil benchmark on the same PC was approximately 1.75 s synthesis for 0.66?0.78 s audio (RTF ~2.26).

## Validation and remaining work

- `tests/test_indic_tiny_tts.py` covers 24 kHz WAV output, English-span handoff, transliteration fallback, and engine ordering without loading model weights.
- Focused regression command: `pytest tests/test_indic_tiny_tts.py tests/test_tamil_voice.py tests/test_speak_fast_voice.py -q` ? 128 passed.
- Full backend suite has not yet been run.
- Human listening and naturalness preference between the female/male voices remain unverified.
- No JARVIS restart was performed; the currently running process may still have the previous imported code.
- RAM headroom was low during the audit; do not run multiple speech models concurrently.

## Local install and smoke validation - 2026-12-15

- Installed the pinned ONNX Runtime snapshots for `sulabhkatiyar/indic-tiny-tts-tamil` and `sulabhkatiyar/indic-tiny-tts-english` into `C:\Users\GOD\.jarvis\models\tts\indic-tiny-tts-ta` and `indic-tiny-tts-en`. The existing ONNX Runtime 1.32.0, NumPy 2.5.5 and Hugging Face Hub 2.4.0 were already present; no dependency install was needed.
- JARVIS `make_engines(indic-en, models_dir)` detects Indic English, Piper, Indic Tamil, MMS Tamil and Windows engines as available. Integrated JARVIS synthesis succeeded for Indian English and Tamil with an English product-name span; both outputs were valid 24 kHz mono WAV.
- Generated local audition files under `training/voice-validation/`: `jarvis_english.wav`, `jarvis_tamil_mixed.wav`, `indic_tamil_verified_female.wav`, and `indic_tamil_verified_male.wav`.
- Direct IndicConformer int8 recognized the two generated pure-Tamil test clips exactly against their known synthetic text. Decode times were 0.87 s for 3.95 s audio and 0.73 s for 1.86 s audio; peak process RSS was 298.8 MB. This is a synthetic functional smoke test, not a human-speech accuracy result.
- Shruti replay on generated audio took 14.72 s for the cold first 3.95 s clip, 1.68 s for the 1.86 s clip, and 0.73 s for the 2.97 s mixed clip. The synthetic mixed phrase did not preserve `Chrome` correctly. Do not claim real-world code-switch accuracy from these generated samples.
- Focused Windows voice regression: `test_shruti_stt.py`, `test_indic_tiny_tts.py`, `test_tamil_voice.py`, `test_speak_fast_voice.py` - **146 passed in 116.20 seconds**.
- No live restart and no real-microphone recording performed. Existing default remains Piper for English; the configured engine order prefers Indic Tiny Tamil when installed, with MMS fallback. `indic-en` is available as an explicit selection, but should not replace Piper until the owner auditions the sample.
- Model cards: Indic Tiny Tamil and Indian English are 22.5M-parameter, 24 kHz CPU-capable models. Respect CC-BY-4.0 attribution requirements for the model and its training data; retain the downloaded LICENSE.md and NOTICE files.

### Remaining validation

1. Owner audition of `jarvis_english.wav` and `jarvis_tamil_mixed.wav`; choose whether Indian English should become default.
2. Real microphone samples for conversational Tamil, code-switching, and Indian English; obtain verified transcripts before calculating WER/CER.
3. Run full backend regression when RAM headroom is comfortably above 2 GB and the laptop is otherwise idle.
4. Keep JARVIS running until the voice choice and remaining tool/dashboard changes are ready for a controlled restart.
