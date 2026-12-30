# JARVIS STT audit and upgrade — 12 December 2026

## Decision

Use a hybrid offline stack rather than forcing one model to solve three different tasks:

| Input | Model | Why |
|---|---|---|
| English | Faster-Whisper `base.en` | Existing English-tuned decoder, JARVIS vocabulary prompt and beam search |
| Pure Tamil | AI4Bharat IndicConformer int8 (ONNX) | Better Tamil read-speech WER than Shruti |
| Tamil-English code-switching | Shruti Tamil (Cactus Whistle) | Keeps a meaningful share of English words in Latin script |
| Uncertain language | Shruti second opinion | Recovers some Whisper language-ID mistakes before decoder selection |

## Current implementation

- Offline listener: `backend/jarvis/listen.py`.
- Whisper `base` still performs the initial language detection (CPU int8).
- English decoding remains `base.en`.
- Shruti is used for Tamil and Tamil-English routing.
- When Shruti's transcript contains Latin-script English words, preserve the Shruti transcript.
- When Shruti returns native-script Tamil without Latin words, use IndicConformer Tamil int8 for the final transcript.
- IndicConformer is lazy-loaded, CPU-only, limited to four threads, and never loaded for English requests.
- If IndicConformer fails or returns non-Tamil output, retain Shruti's transcript.
- No CTC confidence is fabricated: the result metadata marks `confidence_available=false`.
- The installed Sherpa-ONNX 2.0.2 runtime already exists in the backend environment; no new Python dependency was required.

## Public benchmark research

The November 2026 Shruti family report evaluates Tamil on the same test sets and reports:

| Model | Size | FLEURS WER | Kathbath WER | DiarBench mixed WER | English words kept in Latin |
|---|---:|---:|---:|---:|---:|
| Shruti Tamil | 29.7 MB | 38.5 | 33.2 | **52.5** | **51.5%** |
| IndicConformer Tamil int8 | 137.7 MB | **27.8** | **25.0** | 58.7 | 0% |
| SraVaani 1.0 | 908.8 MB | **24.5** | **21.5** | 54.8 | 0% |

Lower WER is better. These are third-party published benchmarks, not measurements of this JARVIS installation. The mixed DiarBench comparison uses different output-script references; preserving English in Latin is an explicit requirement for natural code-switch transcripts.

SraVaani's Tamil average WER is strong (26.2 on its own multi-set benchmark), but its 430M-parameter FP16 checkpoint is about 900 MB and Hugging Face access is gated. It is not the sensible default on this 16 GB machine with other local models and services.

A Tamil Qwen3-ASR fine-tune reports 25.27% WER / 7.95% CER on FLEURS-Tamil, but is a 1.7B-parameter model trained with multi-GPU fine-tuning. Its benchmark is a useful research signal, not an appropriate lightweight laptop default.

Sources:
- Shruti family technical report (Tamil model comparison): https://udgamlabs.com/research/shruti-family
- Shruti source and model: https://github.com/udgamlabs/shruti
- IndicConformer sherpa-onnx export (Tamil int8): https://huggingface.co/parismitaglobalsolutions/indicconformer-sherpa-onnx
- AI4Bharat IndicConformer: https://ai4bharat.iitm.ac.in/areas/model/ASR/IndicConformer/
- SraVaani 1.0 specifications and benchmarks: https://vaani.iisc.ac.in/models/sravaani
- Tamil Qwen3-ASR fine-tune: https://huggingface.co/lemuralabs/tamil-asr-qwen3

## Model installed locally

- Repository: `parismitaglobalsolutions/indicconformer-sherpa-onnx`
- Files: `indicconformer-ta/ta/model.int8.onnx` and `indicconformer-ta/tokens.txt`
- ONNX size: 197,595,513 bytes (about 188.4 MiB); this particular sherpa-onnx export is larger than the 137.7 MB engine-file size in the Shruti report.
- ONNX SHA-256: `abb7b59d706b8d27ba3fb5e5e3db7671c9e1a09bf7bc6122de507c60030e65fb`
- Tokenizer SHA-256: `ee60967630213f31951817ac8b402b92ec18cce80718a24a49b388e56672dfb2`
- The download script pins both hashes and verifies them: `scripts/download_indicconformer_tamil.py`.

## Local IndicConformer replay

CPU-only, two threads, existing JARVIS voice samples. This measures inference speed and memory, not accuracy.

| Clip | Audio | Decode time | RTF |
|---|---:|---:|---:|
| Tamil sample 1 | 5.6 s | 0.83 s | 0.15× |
| Tamil sample 2 | 4.4 s | 0.60 s | 0.14× |
| English control forced to Tamil | 5.2 s | 0.67 s | 0.13× |

- Process RSS before model load: 34.8 MB.
- RSS after model load: 272.4 MB.
- Peak RSS during these runs: 309.4 MB.
- The English control produced Tamil-script nonsense when deliberately forced through IndicConformer. This confirms why language/script routing must happen before this Tamil-only model is selected; it must not replace the English path.

The earlier Shruti replay on four recordings measured RTFs from 0.23× to 1.00×. That run did not have human-verified references either.

A real JARVIS hybrid-path replay on three Tamil-labelled recordings preserved code-switches such as `department`, `money`, `guide`, `maximum`, `signal` and `fine` in Latin script. The router correctly kept these on Shruti rather than forcing them through IndicConformer. Wall times were 2.95 s for 5.6 s audio, 0.47 s for 4.4 s audio and 5.36 s for 6.08 s audio. All three contained Latin words, so they did not exercise the pure-Tamil IndicConformer branch. The direct ONNX benchmark above verifies the model itself; the integration tests verify the pure-Tamil selection and fallback logic.

## Verification

- `py_compile` passed for listener, tests and both model scripts after the hybrid change.
- Focused STT suite: 16 passed in 1.56 seconds. Combined voice/STT regression suite: 162 passed in 54.86 seconds.
- New tests cover model-file detection, Tamil-vs-English script routing, preserving code-switch output, and fallback when IndicConformer fails.
- A direct Sherpa-ONNX inference run completed on the two Tamil samples and one English negative control.
- Model is loaded lazily; no service restart was performed.

## Next STT work

1. Tomorrow's voice test should include pure conversational Tamil, Tamil-English mid-sentence switching, English with an Indian accent, and noisy-room commands.
2. Correct the saved sample transcripts to build a speaker-verified reference set; then score WER/CER rather than guessing accuracy from previous model output.
3. Measure p50/p95 latency under normal JARVIS load and peak RSS when the voice, LLM and dashboard are active.
4. Investigate long English latency separately; do not replace `base.en` without a controlled comparison.
5. Evaluate the SraVaani 0.5-live streaming model later only if the hybrid's latency or natural conversational performance remains insufficient.
6. Keep the JARVIS process running until STT, TTS, tools and dashboard refinements are ready for a coordinated restart.

## Synthetic speech smoke check - 2026-12-15

- Generated Tamil ONNX TTS samples were passed directly to the installed IndicConformer int8 model. The female and male pure-Tamil clips were transcribed exactly against the known generated text; decode times were 0.87 s and 0.73 s. The mixed clip was forced through the Tamil-only recognizer and its English span was transliterated, confirming that mixed speech must remain on the Shruti path.
- Shruti recognized the female synthetic pure-Tamil clip exactly, rendered the male wake-name in Latin, and misheard the English word `Chrome` in the synthetic mixed clip. Cold-start latency was high (14.72 s for the first 3.95 s clip); later clips were 1.68 s and 0.73 s.
- These are model-generated audio samples, not recordings of the owner or representative conversational speech. They are not valid evidence of human WER/CER or real-microphone latency. The next step remains a consented, human-verified reference set.
