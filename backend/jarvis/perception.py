"""Low-cost, privacy-preserving screen-change detection for JARVIS.

This module deliberately does not capture screens, run a vision model, persist pixels,
or perform desktop actions. It compares caller-supplied frames after aggressive
downsampling and retains only the previous tiny grayscale sample plus metadata.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PerceptionResult:
    sequence: int
    changed: bool
    reason: str
    difference: float
    active_window: str
    timestamp: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "changed": self.changed,
            "reason": self.reason,
            "difference": round(self.difference, 4),
            "active_window": self.active_window,
            "timestamp": self.timestamp,
        }


class PerceptionEngine:
    """Compare frames using a 32x18 grayscale signature; never retain full images."""

    WIDTH = 32
    HEIGHT = 18

    def __init__(self, threshold: float = 0.045):
        if not 0.0 < threshold <= 1.0:
            raise ValueError("threshold must be between 0 and 1")
        self.threshold = float(threshold)
        self._lock = threading.Lock()
        self._previous: bytes | None = None
        self._previous_size: tuple[int, int] | None = None
        self._previous_window = ""
        self._sequence = 0
        self._changes = 0
        self._last: PerceptionResult | None = None

    @staticmethod
    def _window_name(value: str | None) -> str:
        return " ".join(str(value or "").split())[:240]

    def observe(self, image: Any, active_window: str = "") -> PerceptionResult:
        """Consume one image and return change metadata; full-resolution pixels are not retained."""
        try:
            size = tuple(image.size)
            if len(size) != 2 or size[0] <= 0 or size[1] <= 0:
                raise ValueError
            sample = image.convert("L").resize((self.WIDTH, self.HEIGHT)).tobytes()
        except Exception as exc:
            raise ValueError("image must be a valid PIL-compatible image") from exc

        window = self._window_name(active_window)
        now = time.time()
        with self._lock:
            self._sequence += 1
            if self._previous is None:
                changed, reason, difference = True, "initial_frame", 1.0
            elif size != self._previous_size:
                changed, reason, difference = True, "screen_dimensions_changed", 1.0
            elif window != self._previous_window:
                changed, reason, difference = True, "active_window_changed", 1.0
            else:
                difference = sum(abs(a - b) for a, b in zip(sample, self._previous)) / (255.0 * len(sample))
                changed = difference >= self.threshold
                reason = "visual_change" if changed else "stable"

            self._previous = sample
            self._previous_size = size
            self._previous_window = window
            if changed:
                self._changes += 1
            result = PerceptionResult(self._sequence, changed, reason, difference, window, now)
            self._last = result
            return result

    def status(self) -> dict[str, Any]:
        """Return metadata only; no pixels, OCR text, or screen contents."""
        with self._lock:
            last = self._last
            return {
                "enabled": True,
                "mode": "on_demand_change_detection",
                "sequence": self._sequence,
                "change_count": self._changes,
                "threshold": self.threshold,
                "last_observation": ({
                    "sequence": last.sequence,
                    "changed": last.changed,
                    "reason": last.reason,
                    "difference": round(last.difference, 4),
                    "timestamp": last.timestamp,
                } if last else None),
                "retained_image_data": "32x18 grayscale sample only" if last else "none",
            }

    def reset(self) -> None:
        with self._lock:
            self._previous = None
            self._previous_size = None
            self._previous_window = ""
            self._last = None
            self._sequence = 0
            self._changes = 0
