"""Only the owner's voice approves; "stop" halts the hands; an action that changed nothing says so."""
import time

import pytest
from PIL import Image

from conftest import run
from jarvis.app import STOP
from jarvis.listen import VoiceService
from jarvis.owner_voice import OwnerVoice
from jarvis.security import SecurityError
from jarvis.tools import desktop


def test_voiceprint_tells_two_voices_apart(tmp_path):
    np = pytest.importorskip("numpy")
    voice = OwnerVoice(tmp_path, tmp_path / "print.npy", embed=lambda a: [1.0, 0.0] if a[0] > 0 else [0.0, 1.0])
    owner, other = np.ones(16000, "float32"), -np.ones(16000, "float32")
    assert voice.score(owner) is None  # not enrolled
    assert not voice.enroll([owner]) and voice.enroll([owner] * 4)
    assert voice.score(owner) == 1.0 and voice.score(other) == 0.0
    assert voice.score(owner[:100]) is None


def test_who_may_say_what(jarvis):
    voice = VoiceService(jarvis)
    stranger = {"voice_checked": True, "owner_score": 0.1}
    assert voice._refuse_voice("yes", stranger) == ""  # default: watch only
    jarvis.db.set_setting("voice", {"owner_voice": "approvals"})
    assert voice._refuse_voice("yes", stranger) and voice._refuse_voice("approve all", stranger)
    assert voice._refuse_voice("yes", {"voice_checked": True, "owner_score": None})  # too short to tell
    assert voice._refuse_voice("yes", {"voice_checked": True, "owner_score": 0.6}) == ""
    assert voice._refuse_voice("yes", {"voice_checked": False}) == ""  # no voiceprint: as before
    assert voice._refuse_voice("what time is it", stranger) == ""
    jarvis.db.set_setting("voice", {"owner_voice": "always"})
    assert voice._refuse_voice("what time is it", stranger) == "ignored"
    assert voice._refuse_voice("stop", stranger) == ""


def test_stop_halts_the_hands(jarvis, monkeypatch):
    monkeypatch.setattr(desktop, "_halted_until", 0.0)
    for words in ("stop", "Jarvis, stop.", "stop it", "cancel"):
        assert STOP.match(words), words
    assert not STOP.match("stop the timer")
    assert run(VoiceService(jarvis).handle("Stop.", "en"))["stopped"]
    assert desktop._halted_until > time.time()
    with pytest.raises(SecurityError, match="said stop"):
        desktop.hands_off(type("Ctx", (), {"actor": "chat"})())


def test_an_action_that_changed_nothing_says_so(monkeypatch):
    screens = [Image.new("RGB", (400, 300), "black")]
    app = type("App", (), {"capabilities": lambda self: {"screen_access": True}, "capture_screen": lambda self: screens[-1]})()
    ctx = type("Ctx", (), {"actor": "chat", "app": app})()
    monkeypatch.setattr(desktop.time, "sleep", lambda s: None)
    before = desktop._glance(ctx)
    assert desktop._checked(ctx, before, {})["screen_changed"] is False
    screens.append(Image.new("RGB", (400, 300), "white"))
    assert desktop._checked(ctx, before, {})["screen_changed"] is True
