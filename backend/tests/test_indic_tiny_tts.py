"""Fast contract tests for the lazy Indic Tiny Tamil engine; no model weights are loaded."""
import io
import wave

import numpy as np

from jarvis.speak import (
    IndicTinyEnglishEngine, IndicTinyTamilEngine, MmsTamilEngine, PiperEngine, WindowsEngine, _wav_bytes, make_engines,
)


class FakeTiny:
    def __init__(self):
        self.seen = []

    def synthesize(self, text, voice, speed):
        self.seen.append((text, voice, speed))
        return np.full(2400, 0.1, dtype=np.float32)


class FakeEnglish:
    def __init__(self):
        self.seen = []

    def wav(self, text, lang, rate):
        self.seen.append((text, lang, rate))
        return _wav_bytes(np.full(800, 0.1, dtype=np.float32), 16000)


def test_indic_tiny_engine_mixes_tamil_and_english_at_24khz():
    engine = IndicTinyTamilEngine("unused")
    engine._tts = FakeTiny()
    engine.english = FakeEnglish()
    text = "\u0bb5\u0ba3\u0b95\u0bcd\u0b95\u0bae\u0bcd Chrome"
    audio = engine.wav(text, "ta", 1.0)
    with wave.open(io.BytesIO(audio)) as wav:
        assert wav.getframerate() == 24000
        assert wav.getnchannels() == 1
        assert wav.getnframes() > 2400
    assert any("\u0bb5" in item[0] for item in engine._tts.seen)
    assert engine.english.seen == [("Chrome", "en", 1.0)]


def test_indic_tiny_engine_uses_model_transliterator_without_english_voice():
    engine = IndicTinyTamilEngine("unused")
    engine._tts = FakeTiny()
    engine.english = None
    engine.wav("\u0bb5\u0ba3\u0b95\u0bcd\u0b95\u0bae\u0bcd Chrome", "ta", 1.0)
    assert any(item[0] == "Chrome" for item in engine._tts.seen)


def test_make_engines_prefers_indic_tiny_then_keeps_mms_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(PiperEngine, "available", lambda self: True)
    monkeypatch.setattr(IndicTinyTamilEngine, "available", lambda self: True)
    monkeypatch.setattr(MmsTamilEngine, "available", lambda self: True)
    monkeypatch.setattr(WindowsEngine, "available", lambda self: False)
    engines = make_engines("piper", tmp_path)
    assert [engine.name for engine in engines] == ["piper", "indic-ta", "mms-ta"]
    assert engines[1].english is engines[0]
    assert engines[2].english is engines[0]



def test_indic_tiny_english_engine_emits_24khz_wav():
    engine = IndicTinyEnglishEngine("unused")
    engine._tts = FakeTiny()
    audio = engine.wav("Hello from JARVIS.", "en", 1.0)
    with wave.open(io.BytesIO(audio)) as wav:
        assert wav.getframerate() == 24000
        assert wav.getnchannels() == 1
        assert wav.getnframes() == 2400
    assert engine._tts.seen == [("Hello from JARVIS.", "female", 1.0)]


def test_make_engines_can_select_indic_english_and_keep_piper_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(IndicTinyEnglishEngine, "available", lambda self: True)
    monkeypatch.setattr(IndicTinyTamilEngine, "available", lambda self: True)
    monkeypatch.setattr(PiperEngine, "available", lambda self: True)
    monkeypatch.setattr(MmsTamilEngine, "available", lambda self: True)
    monkeypatch.setattr(WindowsEngine, "available", lambda self: False)
    engines = make_engines("indic-en", tmp_path)
    assert [engine.name for engine in engines] == ["indic-en", "piper", "indic-ta", "mms-ta"]
    assert engines[2].english is engines[0]
    assert engines[3].english is engines[0]
