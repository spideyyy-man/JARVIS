"""Spoken window keys, "show numbers", "say that again", battery, help and notes."""
import os
import platform
import subprocess
import sys
import time

import pytest

from conftest import run
from jarvis import hands
from jarvis.listen import VoiceService
from jarvis.llm.offline import fast_talk, match_rules
from jarvis.tools.desktop import parse_keys


def rig(jarvis):
    jarvis.db.set_setting("capabilities", {"desktop_control": True, "screen_access": True})
    voice, done = VoiceService(jarvis), []
    for name in ("press_keys", "mouse_click"):
        jarvis.tools.get(name).handler = lambda ctx, _n=name, **a: done.append((_n, a))
    return voice, done


@pytest.mark.skipif(platform.system() != "Windows", reason="needs the Windows keyboard library")
def test_every_spoken_key_is_one_the_keyboard_knows():
    for tool, args in hands.COMMANDS.values():
        if tool == "press_keys":
            assert parse_keys(args["keys"])


def test_show_numbers_then_click_one(jarvis, monkeypatch):
    voice, done = rig(jarvis)
    jarvis.ui_controls = lambda *a: [{"text": "", "type": "Pane", "x": 0, "y": 0, "w": 9, "h": 9},
                                     {"text": "Send", "type": "Button", "x": 100, "y": 200, "w": 40, "h": 20}]
    started = []
    real = subprocess.Popen

    def fake(cmd, **kw):
        started.append(cmd)
        return real([sys.executable, "-c", "import sys; sys.stdin.read()"], **kw)

    monkeypatch.setattr(hands.subprocess, "Popen", fake)
    assert voice.hands.act("click 1") is None  # no numbers on screen: an ordinary request
    assert voice.hands.act("Show numbers.") == "" and started and voice.hands.numbers_left() > 0
    assert voice.hands.act("click 7") is None
    assert voice.hands.act("Click one.") == "" and done == [("mouse_click", {"x": 120, "y": 210})]
    assert not voice.hands.numbers_left()
    voice.hands.act("show numbers")
    voice.stop_speaking()  # "stop" and Esc Esc take them down
    assert not voice.hands.numbers_left()


def test_say_that_again(jarvis):
    voice, said = VoiceService(jarvis), []
    voice.speaker = type("S", (), {"say": lambda self, t: said.append(t) or True, "can_speak": lambda self, lang: True})()
    voice.last_reply = "It is noon."
    assert run(voice.handle("Say that again.", "en"))["repeated"] and said == ["It is noon."]


def test_battery_help_and_notes():
    assert "battery" in fast_talk("how much battery is left?").lower()
    assert "show numbers" in fast_talk("What can you do?")
    assert match_rules("take a note buy milk", {})[1] == ("list_add", {"list_name": "notes", "items": "buy milk"})
    assert match_rules("read my notes", {})[1] == ("list_show", {"list_name": "notes"})


@pytest.mark.skipif(not (platform.system() == "Windows" and os.environ.get("CI")), reason="draws on the screen")
def test_the_real_numbers_window_opens():
    p = subprocess.Popen([sys.executable, "-m", "jarvis.numbers"], stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p.stdin.write("[[10, 10], [200, 40]]")
    p.stdin.close()
    time.sleep(5)
    alive = p.poll() is None
    p.kill()
    assert alive, p.stderr.read()
