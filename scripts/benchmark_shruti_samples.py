"""Replay saved JARVIS voice samples through Shruti Tamil and report latency + transcripts.

This is a timing/qualitative harness, not an accuracy benchmark: saved .txt files contain
prior model outputs, not verified human references. Review transcripts before scoring WER/CER.
Run from backend: python ..\\scripts\\benchmark_shruti_samples.py --limit 12
"""
from __future__ import annotations

import argparse
import json
import os
import time
import wave
from pathlib import Path

# Disable optional usage telemetry before importing the engine.
os.environ.setdefault("CACTUS_TELEMETRY", "0")
os.environ.setdefault("NEEDLE_TELEMETRY", "0")

import numpy as np
from cactus import Whistle, set_threads


def read_audio(path: Path) -> tuple[np.ndarray, float]:
    with wave.open(str(path), "rb") as wav:
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        rate = wav.getframerate()
        frames = wav.getnframes()
        raw = wav.readframes(frames)
    if width != 2:
        raise ValueError(f"{path.name}: expected PCM16, got {width * 8}-bit")
    if rate != 16_000:
        raise ValueError(f"{path.name}: expected 16 kHz, got {rate} Hz")
    audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    return audio, frames / rate


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples-dir", type=Path, default=Path.home() / ".jarvis" / "voice-samples")
    parser.add_argument("--model", type=Path, default=Path.home() / ".jarvis" / "models" / "whisper-ta" / "shruti-tamil.cact")
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args()

    if not args.model.is_file():
        parser.error(f"Shruti model not found: {args.model}")
    files = sorted(args.samples_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime)[-max(1, args.limit):]
    if not files:
        parser.error(f"No WAV samples found in {args.samples_dir}")

    set_threads(max(1, args.threads))
    model = Whistle(str(args.model))
    for path in files:
        audio, audio_seconds = read_audio(path)
        started = time.perf_counter()
        result = model.transcribe(audio)
        elapsed = time.perf_counter() - started
        baseline_path = path.with_suffix(".txt")
        baseline = ""
        if baseline_path.is_file():
            baseline = baseline_path.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        print(json.dumps({
            "file": path.name,
            "audio_seconds": round(audio_seconds, 2),
            "elapsed_seconds": round(elapsed, 2),
            "real_time_factor": round(elapsed / max(audio_seconds, 0.001), 2),
            "language": result.get("language"),
            "decode_tps": result.get("decode_tps"),
            "shruti_text": result.get("text", ""),
            "saved_baseline_text_not_ground_truth": baseline,
        }, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
