"""Is it the owner speaking? A speaker-embedding model (WeSpeaker CAM++, via sherpa-onnx, already installed) turns a
recording into a vector; the voiceprint is the vector of the owner's enrolment recordings. Everything stays on this computer."""
from __future__ import annotations

import hashlib
from pathlib import Path

RATE = 16000
MODEL_NAME = "wespeaker_en_voxceleb_CAM++.onnx"
MODEL_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + MODEL_NAME
MODEL_SHA256 = "00eddc01af58afef93d870df1138e41711619b4b7c1c505b48106ee003daa833"  # GitHub's digest for the release asset
# shortcut: not yet calibrated on the owner's microphone - the voice log records every score; tune after the voice test
THRESHOLD = 0.35
MIN_SECONDS = 1.0  # less speech than this cannot be told apart reliably


def download_model(folder: Path, log=print) -> bool:
    """The speaker model (~29 MB, checksum-checked); skips it when present."""
    import httpx

    dest = Path(folder) / MODEL_NAME
    if dest.is_file():
        return True
    part = dest.with_suffix(".part")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with httpx.stream("GET", MODEL_URL, follow_redirects=True, timeout=httpx.Timeout(120, connect=20)) as r:
            r.raise_for_status()
            with open(part, "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        if hashlib.sha256(part.read_bytes()).hexdigest() != MODEL_SHA256:
            raise ValueError("checksum mismatch")
        part.replace(dest)
        return True
    except Exception as e:  # noqa: BLE001
        log(f"speaker model: failed ({type(e).__name__}: {e})")
        return False
    finally:
        part.unlink(missing_ok=True)


class OwnerVoice:
    def __init__(self, models_dir: Path, print_path: Path, embed=None):
        self.folder, self.path = Path(models_dir), Path(print_path)
        self._embed = embed or self._embed_sherpa
        self._extractor = None

    def ready(self) -> bool:
        return self.path.is_file()

    def _embed_sherpa(self, audio):
        import numpy as np
        import sherpa_onnx

        if self._extractor is None:
            if not download_model(self.folder):
                raise RuntimeError("the speaker model is not available")
            self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
                sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self.folder / MODEL_NAME), num_threads=1))
        stream = self._extractor.create_stream()
        stream.accept_waveform(RATE, audio)
        stream.input_finished()
        return np.array(self._extractor.compute(stream), dtype=np.float32)

    def _unit(self, audio):
        import numpy as np

        v = np.asarray(self._embed(audio), dtype=np.float32)
        return v / (np.linalg.norm(v) or 1.0)

    def enroll(self, clips: list) -> bool:
        """The clips are short ("Jarvis"), so they are joined: one long recording gives a far steadier print."""
        import numpy as np

        audio = np.concatenate([np.asarray(c, dtype=np.float32) for c in clips]) if clips else np.zeros(0, np.float32)
        if len(audio) < 3 * RATE:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "wb") as f:
            np.save(f, self._unit(audio))
        return True

    def score(self, audio) -> float | None:
        """Likeness to the owner (cosine, -1..1); None when there is no voiceprint, too little audio or no model."""
        if not self.ready() or len(audio) < MIN_SECONDS * RATE:
            return None
        try:
            import numpy as np

            return round(float(np.dot(self._unit(audio), np.load(self.path))), 3)
        except Exception:  # noqa: BLE001 - never break listening
            return None
