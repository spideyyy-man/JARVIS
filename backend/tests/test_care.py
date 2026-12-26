import time

from conftest import run

from jarvis import care


def say(jarvis, text):
    return run(jarvis.chat(text))["text"]


def apps(monkeypatch, *names):
    """Fake open apps; closing one removes it unless its name starts with "Unsaved"."""
    open_ = [{"name": n, "key": care._key(n), "gb": 2.0 - i / 2, "windows": [i]} for i, n in enumerate(names)]
    monkeypatch.setattr(care, "open_apps", lambda: list(open_))
    monkeypatch.setattr(care, "close_windows", lambda w: open_.__setitem__(slice(None), [a for a in open_ if a["windows"] != w or a["name"].startswith("Unsaved")]))
    return open_


def test_closes_only_the_app_the_user_names(jarvis, monkeypatch):
    open_ = apps(monkeypatch, "Chrome", "ChatGPT", "Unsaved Word")
    assert "Chrome 2.0 GB" in say(jarvis, "what can I close?")
    assert say(jarvis, "yes").startswith("Which one?")
    assert say(jarvis, "close chatgpt") == "Closed ChatGPT."
    assert [a["name"] for a in open_] == ["Chrome", "Unsaved Word"]
    assert "still open" in say(jarvis, "close unsaved word")


def test_the_morning_of_remembering(jarvis):
    assert "forget that" in say(jarvis, "My favourite colour is blue.")
    assert "favourite colour" in say(jarvis, "what do you know about me?")
    assert "favourite colour" in say(jarvis, "what did I say about colour today?")
    say(jarvis, "My favourite food is dosa.")
    assert say(jarvis, "forget that") == "Forgotten."
    assert [m["content"] for m in jarvis.memory.all() if "dosa" in m["content"]] == []


def test_follows_up_a_reminder_once(jarvis):
    jarvis.db.insert("dev_tasks", {"id": "t1", "project": "", "title": "call the bank", "status": "todo", "due": time.time() - 3 * 3600,
                                   "created": time.time(), "updated": time.time(), "reminded": 1})
    jarvis.care._follow_up()
    assert "call the bank" in jarvis.care.offer["question"]
    assert say(jarvis, "yes, done") == "Marked as done."
    assert jarvis.db.one("SELECT status FROM dev_tasks WHERE id='t1'")["status"] == "done"
    jarvis.care._follow_up()
    assert jarvis.care.offer is None


def test_talk_nearby_after_our_own_question_is_not_a_request(jarvis, monkeypatch):
    chats = []

    async def chat(text, *a, **k):
        chats.append(text)
        return {"text": "Okay.", "conversation_id": "c1"}

    monkeypatch.setattr(jarvis, "chat", chat)
    voice = jarvis.voice
    voice._asked = True
    assert run(voice.handle("அது வந்து", "ta")).get("ignored") and chats == []
    voice._asked = True
    run(voice.handle("close chrome", "en"))
    voice._asked = True
    voice._event("voice.wake", {"trigger": "push-to-talk"})  # called on purpose: anything goes
    run(voice.handle("what time is it", "en"))
    assert chats == ["close chrome", "what time is it"]


def test_the_model_is_not_loaded_ahead_while_memory_is_full(jarvis, monkeypatch):
    from types import SimpleNamespace

    for percent, held in ((96.0, True), (60.0, False)):
        monkeypatch.setattr(care.psutil, "virtual_memory", lambda p=percent: SimpleNamespace(percent=p, available=8e9))
        assert jarvis.care.hold_model() is held
