from pathlib import Path

import numpy as np
from types import SimpleNamespace

from jarvis.config import Settings
from jarvis.listen import LocalListener, has_latin_words, resolve_indicconformer_tamil, resolve_tamil_model


class Detector:
    def detect_language(self, audio):
        return "ta", 0.9, [("ta", 0.9), ("en", 0.1)]


class FakeShruti:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result or {}, error, 0

    def transcribe(self, audio):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


class FakeWhisperTamil:
    def transcribe(self, audio, language=None, **kwargs):
        return iter([SimpleNamespace(text="fallback தமிழ்", no_speech_prob=0.01, avg_logprob=-0.1)]), None


def make_listener(tmp_path):
    model = tmp_path / "models" / "whisper-ta" / "shruti-tamil.cact"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"model")
    fallback = model.parent / "ukta"
    fallback.mkdir()
    (fallback / "model.bin").write_bytes(b"fallback")
    listener = LocalListener(tmp_path / "models", lambda *a: None, lambda *a: None,
                             model_size="small", fast_size="base", english_size="base.en", tamil_model="shruti-tamil")
    listener._whisper = Detector()
    listener._whisper_ready.set()
    listener.keep_samples = False
    return listener


def test_shruti_model_resolves_only_when_installed(tmp_path):
    models = tmp_path / "models"
    assert resolve_tamil_model(models, "shruti-tamil") is None
    path = models / "whisper-ta" / "shruti-tamil.cact"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")
    assert resolve_tamil_model(models, "shruti-tamil") == str(path)


def test_shruti_tamil_is_primary_and_preserves_english_code_switching(tmp_path):
    listener = make_listener(tmp_path)
    model = FakeShruti({"text": "நேரம் என்ன, open Chrome.", "language": "ta", "decode_tps": 52.4})
    listener._shruti_model = lambda: model
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32), language="ta")
    assert text == "நேரம் என்ன, open Chrome."
    assert lang == "ta" and info["model"] == "shruti-tamil" and info["decode_tps"] == 52.4
    assert model.calls == 1


def test_shruti_can_correct_a_false_tamil_language_decision(tmp_path):
    listener = make_listener(tmp_path)
    listener._shruti_model = lambda: FakeShruti({"text": "Open Chrome, please.", "language": "en"})
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32), language="ta")
    assert text == "Open Chrome, please." and lang == "en" and info["model"] == "shruti-tamil"


def test_shruti_failure_falls_back_to_existing_tamil_whisper(tmp_path):
    listener = make_listener(tmp_path)
    listener._shruti_model = lambda: FakeShruti(error=RuntimeError("engine unavailable"))
    listener._tamil_model = lambda: FakeWhisperTamil()
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32), language="ta")
    assert text == "fallback தமிழ்" and lang == "ta" and info["model"] == "tamil-small"


def test_shruti_is_the_default_tamil_backend(tmp_path):
    assert Settings(data_dir=tmp_path).stt_tamil_model == "shruti-tamil"




class FakeWhisperEnglish:
    def transcribe(self, audio, language=None, **kwargs):
        return iter([SimpleNamespace(text=" Open Chrome, please.", no_speech_prob=0.01, avg_logprob=-0.1)]), None


def test_english_stays_on_existing_english_whisper_pipeline(tmp_path):
    listener = make_listener(tmp_path)
    listener._english_model = lambda: FakeWhisperEnglish()
    listener._shruti_model = lambda: (_ for _ in ()).throw(AssertionError("Shruti must not run for English"))
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32), language="en")
    assert text == "Open Chrome, please." and lang == "en" and info["model"] == "base.en"


def test_status_reports_the_actual_shruti_backend(tmp_path):
    listener = make_listener(tmp_path)
    status = listener.status()
    assert status["tamil_backend"] == "shruti-tamil"
    assert "shruti-tamil" in status["model"]


def test_unsupported_whisper_language_is_rechecked_by_shruti_for_tamil_english_mix(tmp_path):
    listener = make_listener(tmp_path)
    listener._whisper.detect_language = lambda audio: ("te", 0.61, [("te", 0.61), ("en", 0.30), ("ta", 0.09)])
    model = FakeShruti({"text": "நிறைய department கூட அவங்க செய்யாததுனால money வரும்", "language": "ta"})
    listener._shruti_model = lambda: model
    listener._tamil_model = lambda: (_ for _ in ()).throw(AssertionError("Shruti result should be used"))
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32))
    assert text.startswith("நிறைய department")
    assert lang == "ta" and info["model"] == "shruti-tamil"
    assert info["language_recheck"] == "shruti-tamil"
    assert model.calls == 1


def test_unsupported_whisper_language_uses_shruti_to_route_back_to_english(tmp_path):
    listener = make_listener(tmp_path)
    listener._whisper.detect_language = lambda audio: ("pt", 0.23, [("pt", 0.23), ("en", 0.18), ("ta", 0.10)])
    model = FakeShruti({"text": "open Chrome please", "language": "en"})
    listener._shruti_model = lambda: model
    listener._english_model = lambda: FakeWhisperEnglish()
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32))
    assert text == "Open Chrome, please."
    assert lang == "en" and info["model"] == "base.en"
    assert info["language_recheck"] == "shruti-tamil"
    assert model.calls == 1


def test_low_confidence_english_detection_gets_a_tamil_second_opinion(tmp_path):
    listener = make_listener(tmp_path)
    listener._whisper.detect_language = lambda audio: ("en", 0.27, [("en", 0.51), ("ta", 0.42)])
    model = FakeShruti({"text": "இப்போது open Chrome பண்ணு", "language": "ta"})
    listener._shruti_model = lambda: model
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32))
    assert text == "இப்போது open Chrome பண்ணு"
    assert lang == "ta" and info["model"] == "shruti-tamil"
    assert model.calls == 1


def test_failed_ambiguous_language_recheck_falls_back_to_tamil_whisper_once(tmp_path):
    listener = make_listener(tmp_path)
    listener._whisper.detect_language = lambda audio: ("te", 0.61, [("te", 0.61), ("ta", 0.30), ("en", 0.09)])
    model = FakeShruti(error=RuntimeError("engine unavailable"))
    listener._shruti_model = lambda: model
    listener._tamil_model = lambda: FakeWhisperTamil()
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32))
    assert text == "fallback தமிழ்" and lang == "ta"
    assert info["model"] == "tamil-small" and info["language_recheck"] == "shruti-tamil"
    assert model.calls == 1


def test_indicconformer_model_resolves_only_when_both_files_are_installed(tmp_path):
    assert resolve_indicconformer_tamil(tmp_path) is None
    root = tmp_path / "indicconformer-ta"
    (root / "ta").mkdir(parents=True)
    (root / "ta" / "model.int8.onnx").write_bytes(b"onnx")
    assert resolve_indicconformer_tamil(tmp_path) is None
    (root / "tokens.txt").write_text("token", encoding="utf-8")
    assert resolve_indicconformer_tamil(tmp_path) == (str(root / "ta" / "model.int8.onnx"), str(root / "tokens.txt"))


def test_tamil_router_detects_english_words_without_mistaking_tamil_for_mixed():
    assert not has_latin_words("நேரம் என்ன இப்போது")
    assert has_latin_words("இப்போது open Chrome பண்ணு")


def test_pure_tamil_uses_indicconformer_and_keeps_shruti_as_router(tmp_path):
    listener = make_listener(tmp_path)
    listener.indicconformer_paths = ("model.int8.onnx", "tokens.txt")
    shruti = FakeShruti({"text": "நேரம் என்ன இப்போது", "language": "ta"})
    listener._shruti_model = lambda: shruti
    calls = []
    listener._indicconformer_transcribe = lambda audio: calls.append(len(audio)) or "நேரம் என்ன இப்போது"
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32), language="ta")
    assert text == "நேரம் என்ன இப்போது" and lang == "ta"
    assert info["model"] == "indicconformer-ta-int8"
    assert info["confidence_available"] is False
    assert info["tamil_script_router"] == "indicconformer-ta-int8"
    assert shruti.calls == 1 and calls == [16000]


def test_tamil_english_code_switch_keeps_shruti_and_skips_indicconformer(tmp_path):
    listener = make_listener(tmp_path)
    listener.indicconformer_paths = ("model.int8.onnx", "tokens.txt")
    shruti = FakeShruti({"text": "இப்போது open Chrome பண்ணு", "language": "ta"})
    listener._shruti_model = lambda: shruti
    listener._indicconformer_transcribe = lambda audio: (_ for _ in ()).throw(AssertionError("mixed speech must stay on Shruti"))
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32), language="ta")
    assert text == "இப்போது open Chrome பண்ணு" and lang == "ta"
    assert info["model"] == "shruti-tamil"
    assert "tamil_script_router" not in info
    assert shruti.calls == 1


def test_indicconformer_failure_preserves_shruti_transcript(tmp_path):
    listener = make_listener(tmp_path)
    listener.indicconformer_paths = ("model.int8.onnx", "tokens.txt")
    shruti = FakeShruti({"text": "நேரம் என்ன இப்போது", "language": "ta"})
    listener._shruti_model = lambda: shruti
    listener._indicconformer_transcribe = lambda audio: (_ for _ in ()).throw(RuntimeError("onnx runtime failed"))
    text, lang, info = listener.transcribe(np.zeros(16000, dtype=np.float32), language="ta")
    assert text == "நேரம் என்ன இப்போது" and lang == "ta"
    assert info["model"] == "shruti-tamil"
    assert info["tamil_script_router"] == "indicconformer-ta-int8"
