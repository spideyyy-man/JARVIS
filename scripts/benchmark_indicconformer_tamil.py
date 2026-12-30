"""Benchmark installed IndicConformer Tamil on saved JARVIS WAV samples.

Run from project root:
  python scripts/benchmark_indicconformer_tamil.py --limit 12
This reports latency and transcripts, not accuracy: saved JARVIS .txt files are not verified references.
"""
from __future__ import annotations

import argparse
import json
import time
import wave
from pathlib import Path

import numpy as np
import psutil
import sherpa_onnx


def read_audio(path: Path) -> tuple[np.ndarray, float]:
    with wave.open(str(path), "rb") as wav:
        channels, width, rate, frames = (
            wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()
        )
        raw = wav.readframes(frames)
    if width != 2 or rate != 16_000:
        raise ValueError(f"{path.name}: expected 16 kHz PCM16, got {rate} Hz / {width * 8}-bit")
    audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    return np.ascontiguousarray(audio), frames / rate


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models-dir", type=Path, default=Path.home() / ".jarvis" / "models" / "indicconformer-ta")
    parser.add_argument("--samples-dir", type=Path, default=Path.home() / ".jarvis" / "voice-samples")
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    model, tokens = args.models_dir / "ta" / "model.int8.onnx", args.models_dir / "tokens.txt"
    if not model.is_file() or not tokens.is_file():
        parser.error("IndicConformer Tamil model is missing; run scripts/download_indicconformer_tamil.py first")

    process = psutil.Process()
    rss_before = process.memory_info().rss
    recognizer = sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
        model=str(model), tokens=str(tokens), num_threads=max(1, min(4, args.threads)),
        sample_rate=16_000, feature_dim=80, decoding_method="greedy_search", provider="cpu",
    )
    rss_loaded = process.memory_info().rss
    samples = sorted(args.samples_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime)[-max(1, args.limit):]
    if not samples:
        parser.error(f"No WAV files found in {args.samples_dir}")

    durations, latencies = [], []
    for path in samples:
        audio, seconds = read_audio(path)
        stream = recognizer.create_stream()
        stream.accept_waveform(16_000, audio)
        started = time.perf_counter()
        recognizer.decode_stream(stream)
        elapsed = time.perf_counter() - started
        result = str(stream.result.text or "").strip()
        durations.append(seconds)
        latencies.append(elapsed)
        print(json.dumps({
            "file": path.name, "audio_seconds": round(seconds, 2),
            "latency_seconds": round(elapsed, 2),
            "real_time_factor": round(elapsed / max(seconds, 0.001), 3),
            "text": result, "rss_mb": round(process.memory_info().rss / 1048576, 1),
        }, ensure_ascii=True), flush=True)

    print(json.dumps({
        "samples": len(samples), "total_audio_seconds": round(sum(durations), 2),
        "total_decode_seconds": round(sum(latencies), 2),
        "median_real_time_factor": round(float(np.median([t / d for t, d in zip(latencies, durations)])), 3),
        "rss_before_mb": round(rss_before / 1048576, 1),
        "rss_after_load_mb": round(rss_loaded / 1048576, 1),
        "rss_peak_mb": round(process.memory_info().rss / 1048576, 1),
    }), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
