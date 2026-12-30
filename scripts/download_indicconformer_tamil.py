"""Download the pinned int8 AI4Bharat IndicConformer Tamil ONNX model for JARVIS.

Run: python scripts/download_indicconformer_tamil.py
The model is optional; JARVIS falls back to Shruti when the files are absent.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from huggingface_hub import hf_hub_download

REPO = "parismitaglobalsolutions/indicconformer-sherpa-onnx"
FILES = {
    "tokens.txt": "ee60967630213f31951817ac8b402b92ec18cce80718a24a49b388e56672dfb2",
    "ta/model.int8.onnx": "abb7b59d706b8d27ba3fb5e5e3db7671c9e1a09bf7bc6122de507c60030e65fb",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    destination = Path.home() / ".jarvis" / "models" / "indicconformer-ta"
    destination.mkdir(parents=True, exist_ok=True)
    for filename, expected in FILES.items():
        path = Path(hf_hub_download(repo_id=REPO, filename=filename, local_dir=str(destination)))
        actual = sha256(path)
        if actual != expected:
            raise RuntimeError(f"SHA-256 mismatch for {filename}: {actual}")
        print(f"verified {filename}: {path.stat().st_size:,} bytes sha256={actual}")
    print(f"IndicConformer Tamil installed at {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
