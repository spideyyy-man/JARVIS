"""Paths are spoken as a person would say them, and the Indic Tamil voice is chosen by setting (2026-12-24)."""
from jarvis.speak import IndicTinyEngine, make_engines, speakable


def test_paths_are_not_recited_symbol_by_symbol():
    assert speakable("Saved to d:/linkedin/someth9nig.") == "Saved to someth9nig in linkedin."
    assert speakable(r"Made C:\Users\GOD\OneDrive\Desktop\JARVIS Tamil voices") == "Made Desktop, JARVIS Tamil voices"
    assert speakable(r"See `D:\spideyy\Marketing Content\post_draft.md`") == "See post draft.md in Marketing Content"
    assert speakable("Open ~/.jarvis/models/tts and D:\\") == "Open models, tts and drive D"
    assert speakable("Release releases/84778ce0a1b2c3d4e5/backend/app.py, commit 078b2a0") == "Release app.py in backend, commit"
    for plain in ("Take 1/2 of it and/or 3.5 GB", "12/24/2026 at 10:30"):
        assert speakable(plain) == plain
    assert speakable("இது d:/linkedin/post.txt இல் உள்ளது") == "இது linkedin post.txt இல் உள்ளது"


def test_tamil_voice_choice_and_english_words(tmp_path):
    names = lambda **kw: [e.name for e in make_engines("piper", tmp_path, **kw)]  # noqa: E731
    assert "mms-ta" not in names()  # no model files: no engine at all
    for part in ("tts/mms-tam/model.onnx", "tts/mms-tam/tokens.txt", "tts/indic-tiny-tts-ta/config.json",
                 *(f"tts/indic-tiny-tts-ta/onnx/{n}.onnx" for n in ("text_encoder", "flow_decoder", "vocoder"))):
        (tmp_path / part).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / part).write_bytes(b"x")
    assert names()[:2] == ["indic-female", "mms-ta"]
    for part in ("config.json", "onnx/kuyil_acoustic.onnx", "pivo/onnx/conditioning.onnx", "pivo/onnx/vocoder_step.onnx"):
        (tmp_path / "tts" / "kuyil" / part).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "tts" / "kuyil" / part).write_bytes(b"x")
    assert names(tamil="male")[:2] == ["kuyil-male", "mms-ta"]
    assert names(tamil="mms")[0] == "mms-ta"
    voice = IndicTinyEngine(tmp_path, english=None)
    voice._words = {"chrome": "குரோம்"}
    assert voice.in_tamil_script("Chrome xyz A திற") == "குரோம் xyz A திற"


def test_kuyil_reads_tamil_english_and_numbers():
    from jarvis.kuyil_frontend import SYMBOLS, phonemize

    phones = phonemize("Chrome-ல 10 file இருக்கு.")
    assert phones and set(phones) <= set(SYMBOLS) and phones[-1] == "."
