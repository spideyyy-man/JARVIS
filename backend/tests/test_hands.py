"""Voice as the keyboard (hands.py): only exact phrases act, only with desktop_control on."""
from conftest import run
from jarvis.listen import VoiceService


def rig(jarvis, on=True):
    jarvis.db.set_setting("capabilities", {"desktop_control": on})
    done = []
    for name in ("type_text", "press_keys", "mouse_scroll"):
        jarvis.tools.get(name).handler = lambda ctx, _n=name, **a: done.append((_n, a))
    return VoiceService(jarvis), done


def say(voice, text):
    return run(voice.handle(text, "en"))


def test_dictation_types_until_stopped_and_can_take_back(jarvis):
    voice, done = rig(jarvis)
    say(voice, "Jarvis, start dictation.")
    say(voice, "Hello there.")
    assert done == [("type_text", {"text": "Hello there. "})] and voice.hands.dictating()
    say(voice, "scratch that")
    assert done[1:] == [("press_keys", {"keys": "backspace"})] * len("Hello there. ")
    say(voice, "new line")
    say(voice, "stop dictation")
    assert done[-1] == ("press_keys", {"keys": "shift+enter"}) and not voice.hands.dictating()
    assert jarvis.db.query("SELECT * FROM messages") == []  # dictated words are not chat history


def test_plain_keys_run_at_once_but_sentences_do_not(jarvis):
    voice, done = rig(jarvis)
    say(voice, "Scroll down.")
    say(voice, "please copy")
    assert done == [("mouse_scroll", {"amount": -5}), ("press_keys", {"keys": "ctrl+c"})]
    assert voice.hands.act("copy the report to my desktop") is None
    assert voice.hands.act("what time is it") is None


def test_nothing_happens_without_desktop_control(jarvis):
    voice, done = rig(jarvis, on=False)
    assert "desktop control" in say(voice, "start dictation")["text"]
    assert done == [] and not voice.hands.dictating()
