"""Low-cost screen-change detection and capability-gated continuous sampling.

Only a 32x18 grayscale signature is retained. Screenshots are transient, OCR is not
run by the sampler, and no observation is persisted. Sampling is dormant unless the
owner has enabled screen_access.
"""
from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable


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
        """Return metadata only; no pixels, OCR text, or window title."""
        with self._lock:
            last = self._last
            return {
                "enabled": True,
                "mode": "change_detection",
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


class PerceptionSampler:
    """Adaptive, low-rate sampler that is strictly gated by the screen_access capability."""

    def __init__(
        self,
        engine: PerceptionEngine,
        *,
        capture: Callable[[], Any],
        active_window: Callable[[], str],
        enabled: Callable[[], bool],
        stable_interval: float = 5.0,
        change_interval: float = 1.5,
        burst_seconds: float = 8.0,
        disabled_interval: float = 3.0,
    ):
        if min(stable_interval, change_interval, disabled_interval) <= 0 or burst_seconds < 0:
            raise ValueError("sampling intervals must be positive and burst_seconds cannot be negative")
        self.engine = engine
        self.capture = capture
        self.active_window = active_window
        self.enabled = enabled
        self.stable_interval = float(stable_interval)
        self.change_interval = float(change_interval)
        self.burst_seconds = float(burst_seconds)
        self.disabled_interval = float(disabled_interval)
        self._task: asyncio.Task | None = None
        self._was_enabled = False
        self._last_change = 0.0
        self._last_error = ""

    def _capture_pair(self):
        image = self.capture()
        try:
            window = self.active_window()
        except Exception:
            # A platform may support screen capture but not foreground-window lookup.
            window = ""
        return image, window

    async def sample_once(self) -> PerceptionResult | None:
        """Take one observation only when the explicit screen permission is enabled."""
        if not self.enabled():
            # Also clear any baseline created by an on-demand screen_read before the
            # sampler's first tick; permission-off must never retain a screen signature.
            self.engine.reset()
            self._was_enabled = False
            self._last_error = ""
            return None
        self._was_enabled = True
        image, window = await asyncio.to_thread(self._capture_pair)
        result = self.engine.observe(image, window)
        if result.changed:
            self._last_change = time.monotonic()
        self._last_error = ""
        return result

    def next_interval(self) -> float:
        if not self._was_enabled:
            return self.disabled_interval
        if time.monotonic() - self._last_change <= self.burst_seconds:
            return self.change_interval
        return self.stable_interval

    async def _run(self) -> None:
        while True:
            try:
                await self.sample_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = type(exc).__name__
            await asyncio.sleep(self.next_interval())

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="jarvis-perception-sampler")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.engine.reset()
        self._was_enabled = False

    def status(self) -> dict[str, Any]:
        return {
            "running": bool(self._task and not self._task.done()),
            "screen_access": bool(self.enabled()),
            "interval_seconds": self.next_interval(),
            "last_error": self._last_error,
            "engine": self.engine.status(),
        }
