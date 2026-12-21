import asyncio

from PIL import Image

from jarvis.perception import PerceptionEngine, PerceptionSampler


def test_first_frame_is_initial_observation():
    engine = PerceptionEngine()
    result = engine.observe(Image.new("RGB", (640, 480), "black"), "Desktop")
    assert result.changed
    assert result.reason == "initial_frame"
    assert result.sequence == 1


def test_identical_frames_are_stable():
    engine = PerceptionEngine()
    frame = Image.new("RGB", (640, 480), "black")
    engine.observe(frame, "Desktop")
    result = engine.observe(frame.copy(), "Desktop")
    assert not result.changed
    assert result.reason == "stable"
    assert result.difference == 0


def test_large_visual_change_is_detected():
    engine = PerceptionEngine()
    engine.observe(Image.new("RGB", (640, 480), "black"), "Desktop")
    result = engine.observe(Image.new("RGB", (640, 480), "white"), "Desktop")
    assert result.changed
    assert result.reason == "visual_change"
    assert result.difference == 1


def test_active_window_change_is_detected_even_if_pixels_match():
    engine = PerceptionEngine()
    frame = Image.new("RGB", (640, 480), "black")
    engine.observe(frame, "Notepad")
    result = engine.observe(frame.copy(), "Chrome")
    assert result.changed
    assert result.reason == "active_window_changed"


def test_screen_dimension_change_is_detected():
    engine = PerceptionEngine()
    engine.observe(Image.new("RGB", (640, 480), "black"), "Desktop")
    result = engine.observe(Image.new("RGB", (800, 600), "black"), "Desktop")
    assert result.changed
    assert result.reason == "screen_dimensions_changed"


def test_status_contains_metadata_not_screen_text_or_pixels():
    engine = PerceptionEngine()
    engine.observe(Image.new("RGB", (640, 480), "black"), "Private window")
    status = engine.status()
    assert status["sequence"] == 1
    assert status["change_count"] == 1
    assert "retained_image_data" in status
    assert "Private window" not in str(status)


def test_reset_clears_observation_state():
    engine = PerceptionEngine()
    frame = Image.new("RGB", (640, 480), "black")
    engine.observe(frame, "Desktop")
    engine.reset()
    assert engine.status()["sequence"] == 0
    assert engine.observe(frame, "Desktop").reason == "initial_frame"


def test_sampler_does_not_capture_when_screen_access_is_disabled():
    enabled = False
    captures = []
    engine = PerceptionEngine()
    # Simulate a prior on-demand screen_read that happened before the sampler's first tick.
    engine.observe(Image.new("RGB", (32, 18), "black"), "Private window")
    sampler = PerceptionSampler(
        engine,
        capture=lambda: captures.append(True) or Image.new("RGB", (32, 18), "black"),
        active_window=lambda: "Desktop",
        enabled=lambda: enabled,
    )

    async def scenario():
        assert await sampler.sample_once() is None
        assert sampler.status()["engine"]["sequence"] == 0

    asyncio.run(scenario())
    assert captures == []


def test_sampler_observes_only_with_permission_and_resets_when_revoked():
    state = {"enabled": True}
    captures = []
    sampler = PerceptionSampler(
        PerceptionEngine(),
        capture=lambda: captures.append(True) or Image.new("RGB", (32, 18), "black"),
        active_window=lambda: "Private window",
        enabled=lambda: state["enabled"],
    )

    async def scenario():
        result = await sampler.sample_once()
        assert result and result.reason == "initial_frame"
        assert sampler.status()["engine"]["sequence"] == 1
        assert sampler.next_interval() == sampler.change_interval
        state["enabled"] = False
        assert await sampler.sample_once() is None
        assert sampler.status()["engine"]["sequence"] == 0
        assert sampler.next_interval() == sampler.disabled_interval

    asyncio.run(scenario())
    assert len(captures) == 1


def test_sampler_uses_slower_interval_after_quiet_period(monkeypatch):
    import jarvis.perception as perception

    sampler = PerceptionSampler(
        PerceptionEngine(),
        capture=lambda: Image.new("RGB", (32, 18), "black"),
        active_window=lambda: "Desktop",
        enabled=lambda: True,
        stable_interval=5,
        change_interval=1.5,
        burst_seconds=8,
    )
    sampler._was_enabled = True
    sampler._last_change = 10.0
    monkeypatch.setattr(perception.time, "monotonic", lambda: 20.0)
    assert sampler.next_interval() == sampler.stable_interval


def test_sampler_continues_if_foreground_window_lookup_fails():
    sampler = PerceptionSampler(
        PerceptionEngine(),
        capture=lambda: Image.new("RGB", (32, 18), "black"),
        active_window=lambda: (_ for _ in ()).throw(RuntimeError("unsupported")),
        enabled=lambda: True,
    )

    async def scenario():
        result = await sampler.sample_once()
        assert result is not None
        assert result.reason == "initial_frame"
        assert result.active_window == ""

    asyncio.run(scenario())
