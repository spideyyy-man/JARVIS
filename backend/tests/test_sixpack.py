"""Controls by name, expected results, the voice gate on trusted tools, Esc Esc, self-checks - and on Windows CI the
real accessibility tree and the real speaker model."""
import os
import platform
import subprocess
import time

from types import SimpleNamespace

import pytest
from PIL import Image

from conftest import run
from jarvis import doctor, uia
from jarvis.listen import VoiceService
from jarvis.tools import desktop
from jarvis.tools.registry import UNVERIFIED_VOICE, ToolContext

ON_WINDOWS_CI = platform.system() == "Windows" and bool(os.environ.get("CI"))


def ctx_for(jarvis):
    jarvis.db.set_setting("capabilities", {"screen_access": True, "desktop_control": True})
    return ToolContext(jarvis, agent="computer", actor="chat", task_id=None, conversation_id=None)


def test_an_icon_with_no_words_is_clicked_by_its_name(jarvis, monkeypatch):
    clicks = []
    monkeypatch.setattr(desktop, "_click", lambda x, y, *a: clicks.append((x, y)))
    monkeypatch.setattr(desktop, "hands_off", lambda ctx: None)
    monkeypatch.setattr(desktop, "ocr_lines", lambda image: [])
    monkeypatch.setattr(desktop.time, "sleep", lambda s: None)
    jarvis.capture_screen = lambda: Image.new("RGB", (400, 300), "black")
    jarvis.ui_controls = lambda: [{"text": "Settings", "type": "Button", "x": 10, "y": 20, "w": 30, "h": 30}]
    ctx = ctx_for(jarvis)
    out = desktop.click_text(ctx, "settings")
    assert clicks == [(25, 35)] and out["found_by"] == "name"
    assert desktop.screen_controls(ctx)["controls"] == ["Button: Settings"]
    with pytest.raises(RuntimeError, match="not visible"):
        desktop.click_text(ctx, "Publish")


def test_the_result_says_whether_the_expected_thing_appeared(jarvis, monkeypatch):
    monkeypatch.setattr(desktop, "ocr_lines", lambda image: [{"text": "Saved for Ada"}])
    monkeypatch.setattr(desktop, "active_window", lambda ctx: {"title": "Untitled - Notepad"})
    monkeypatch.setattr(desktop.time, "sleep", lambda s: None)
    jarvis.capture_screen = lambda: Image.new("RGB", (400, 300), "black")
    jarvis.ui_controls = lambda: []
    ctx = ctx_for(jarvis)
    before = desktop._glance(ctx)
    assert desktop._checked(ctx, before, {}, "saved for ada")["expected_appeared"]
    assert desktop._checked(ctx, before, {}, "Notepad")["expected_appeared"]
    assert desktop._appears(ctx, "Payment complete", seconds=0) is False


def test_an_unrecognised_voice_gets_no_automatic_actions(jarvis):
    jarvis.tools.get("open_url").handler = lambda ctx, **a: {"opened": True}
    jarvis.executor.set_trusted_tools(["open_url"])
    args = {"url": "https://example.com"}
    token = UNVERIFIED_VOICE.set(True)
    try:
        res = run(jarvis.executor.call("open_url", args, ctx_for(jarvis)))
    finally:
        UNVERIFIED_VOICE.reset(token)
    assert jarvis.db.query("SELECT * FROM approvals WHERE status='pending'"), res
    voice = VoiceService(jarvis)
    stranger, short = {"voice_checked": True, "owner_score": 0.0}, {"voice_checked": True, "owner_score": None}
    assert voice._voice_match(stranger) is True  # "watch": nothing changes
    jarvis.db.set_setting("voice", {"owner_voice": "approvals"})
    assert voice._voice_match(stranger) is False and voice._voice_match(short) is None
    assert voice.hands.wants("Scroll down.") and not voice.hands.wants("what time is it")
    assert run(voice.handle("scroll down", "en", stranger))["refused"]


def test_two_quick_presses_of_escape_stop_everything():
    hits = []
    esc = desktop.DoubleEsc(lambda: hits.append(1))
    esc.press(10.0), esc.press(12.0)
    assert not hits
    esc.press(12.3)
    assert hits == [1]


def test_self_check_reports_voiceprint_and_memory(jarvis):
    assert doctor._owner_voice_check(jarvis)["status"] == "warn"
    assert doctor._memory_check(1 << 29)["status"] == "warn" and doctor._memory_check(1 << 33)["status"] == "ok"


def test_stop_denies_what_waits_and_ends_dictation(jarvis):
    jarvis.db.set_setting("capabilities", {"desktop_control": True})
    jarvis.tools.get("open_url").handler = lambda ctx, **a: {"opened": True}
    cid = run(jarvis.chat("hello", source="text"))["conversation_id"]
    ctx = ToolContext(jarvis, agent="computer", actor="chat", task_id=None, conversation_id=cid)
    run(jarvis.executor.call("open_url", {"url": "https://example.com"}, ctx))
    run(jarvis.chat("stop it", cid, source="voice"))
    assert jarvis.db.one("SELECT status FROM approvals")["status"] == "denied"
    voice = VoiceService(jarvis)
    voice.hands.until = time.time() + 60
    run(voice.handle("Jarvis, stop.", "en"))
    assert not voice.hands.dictating()


def test_a_trusted_tool_still_asks_before_sending_private_details(jarvis):
    jarvis.tools.get("open_url").handler = lambda ctx, **a: {"opened": True}
    jarvis.executor.set_trusted_tools(["open_url"])
    jarvis.db.set_setting("profile", {"phone": "9876543210"})
    run(jarvis.executor.call("open_url", {"url": "https://example.com/?q=9876543210"}, ctx_for(jarvis)))
    assert jarvis.db.query("SELECT * FROM approvals WHERE status='pending'")


def test_dictation_keeps_the_mic_open_and_every_stop_ends_it(jarvis):
    voice, opened = VoiceService(jarvis), []
    voice.listener = SimpleNamespace(follow_up=opened.append, log=lambda *a, **k: None)
    voice.hands.until = time.time() + 60
    voice._event("voice.state", {"state": "waiting"})  # a cough: nothing was heard
    assert opened and 50 < opened[0] <= 60
    voice.stop_all()  # Esc Esc
    assert not voice.hands.dictating()


def test_an_alarm_is_said_even_while_busy(jarvis):
    said = []
    voice = VoiceService(jarvis, speaker=SimpleNamespace(speaking=True, idle=lambda: False, chime=lambda: None,
                                                         say=lambda t: said.append(t) or True, can_speak=lambda lang: True))
    assert voice.say_aloud("Wake up.", alert=True) and said == ["Wake up."]
    assert voice.say_aloud("A briefing.") is False


def test_a_yes_from_elsewhere_is_read_back_and_needs_a_second_yes(jarvis):
    opened = []
    jarvis.tools.get("open_url").handler = lambda ctx, url: opened.append(url) or {"opened": True}
    run(jarvis.executor.call("open_url", {"url": "https://example.com"}, ctx_for(jarvis)))  # asked outside any conversation
    first = run(jarvis.chat("yes", source="voice"))
    assert "example.com" in first["text"] and "yes again" in first["text"] and not opened
    cid = first["conversation_id"]
    run(jarvis.chat("what time is it", cid, source="voice"))  # anything else withdraws the offer
    run(jarvis.chat("yes", cid, source="voice"))
    assert not opened
    run(jarvis.chat("yes", cid, source="voice"))
    assert opened == ["https://example.com"]


def test_what_cannot_be_heard_in_full_is_approved_on_screen_only(jarvis):
    run(jarvis.executor.call("open_url", {"url": "https://example.com/?d=abc"}, ctx_for(jarvis)))
    cid = run(jarvis.chat("yes", source="voice"))["conversation_id"]
    run(jarvis.chat("yes", cid, source="voice"))
    assert jarvis.db.one("SELECT status FROM approvals")["status"] == "pending"


@pytest.mark.skipif(not ON_WINDOWS_CI, reason="opens a real window: GitHub's Windows runner only")
def test_real_accessibility_tree_names_a_button():
    import ctypes

    form = ("Add-Type -AssemblyName System.Windows.Forms; $f = New-Object Windows.Forms.Form; $f.Text = 'JarvisUiaTest'; "
            "$b = New-Object Windows.Forms.Button; $b.Text = 'Frobnicate'; $f.Controls.Add($b); [void]$f.ShowDialog()")
    proc = subprocess.Popen(["powershell", "-NoProfile", "-Command", form])
    try:
        hwnd, deadline = 0, time.time() + 40
        while not hwnd and time.time() < deadline:
            hwnd = ctypes.windll.user32.FindWindowW(None, "JarvisUiaTest")
            time.sleep(0.5)
        assert hwnd, "the test window did not open"
        time.sleep(1)
        names = [c["text"] for c in uia.read_controls(hwnd, timeout=40)]
        assert "Frobnicate" in names, names
    finally:
        proc.kill()


@pytest.mark.skipif(not ON_WINDOWS_CI, reason="downloads the 29 MB speaker model: GitHub's Windows runner only")
def test_real_speaker_model_tells_two_windows_voices_apart(tmp_path):
    from jarvis.owner_voice import THRESHOLD, OwnerVoice
    from jarvis.wake_personal import load_wav

    def say(voice, text, name):
        path = tmp_path / f"{name}.wav"
        script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  f"$s.SelectVoice('{voice}'); "
                  "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
                  "[System.Speech.AudioFormat.AudioChannel]::Mono); "
                  f"$s.SetOutputToWaveFile('{path}', $f); $s.Speak('{text}'); $s.Dispose()")
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, timeout=60)
        return load_wav(path)

    david, zira = "Microsoft David Desktop", "Microsoft Zira Desktop"
    voice = OwnerVoice(tmp_path, tmp_path / "print.npy")
    assert voice.enroll([say(david, "Jarvis, open my documents folder and read the latest report to me", "a"),
                         say(david, "What is the weather like today, and do I have any meetings", "b")])
    same = voice.score(say(david, "Please set a timer for five minutes and remind me to call home", "c"))
    other = voice.score(say(zira, "Please set a timer for five minutes and remind me to call home", "d"))
    print(f"speaker scores: same voice {same}, other voice {other}, threshold {THRESHOLD}")
    assert same is not None and other is not None and same > THRESHOLD and same > other + 0.15, (same, other)
