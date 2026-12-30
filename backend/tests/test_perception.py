from PIL import Image

from jarvis.perception import PerceptionEngine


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
    assert "Private window" not in str(status["last_observation"])


def test_reset_clears_observation_state():
    engine = PerceptionEngine()
    frame = Image.new("RGB", (640, 480), "black")
    engine.observe(frame, "Desktop")
    engine.reset()
    assert engine.status()["sequence"] == 0
    assert engine.observe(frame, "Desktop").reason == "initial_frame"
