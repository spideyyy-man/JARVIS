"""Bring your own key: the key stays in the keyring, is never echoed or sent to a new address, and switching is live."""
import json

import httpx
import pytest

from conftest import run
from jarvis import byok


@pytest.fixture
def vault(monkeypatch):
    store = {}
    monkeypatch.setattr(byok, "get_secret", store.get)
    monkeypatch.setattr(byok, "store_secret", lambda n, v: store.__setitem__(n, v) or True)
    monkeypatch.setattr(byok, "delete_secret", lambda n: store.pop(n, None))
    return store


def server(request):
    if request.headers.get("authorization") != "Bearer good-key":
        return httpx.Response(401, text="bad key " + request.headers.get("authorization", ""))
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": [{"id": "models/b"}, {"id": "a"}]})
    body = json.loads(request.content)
    reply = {"choices": [{"message": {"content": "OK"}}]}
    if body.get("stream"):
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n')
    return httpx.Response(200, json=reply)


def test_save_use_and_forget(jarvis, vault):
    jarvis.http_transport = httpx.MockTransport(server)
    with pytest.raises(ValueError) as e:
        run(byok.save(jarvis, "groq", "wrong-key"))
    assert "wrong-key" not in str(e.value) and not vault

    assert run(byok.save(jarvis, "groq", "good-key")) == ["a", "b"]
    run(byok.use(jarvis, "groq", "a"))
    run(jarvis.switch_model())
    assert (jarvis.llm.primary.name, jarvis.llm.primary.model) == ("cloud", "a")
    assert jarvis.llm.providers[-1].name == "offline" and jarvis.root_agent() == "orchestrator"
    assert "good-key" not in json.dumps(byok.listing(jarvis.db)) + json.dumps(jarvis.db.get_setting("byok"))

    byok.forget(jarvis, "groq")
    run(jarvis.switch_model())
    assert jarvis.llm.primary.name != "cloud" and not vault


def test_a_stored_key_never_goes_to_a_new_address(jarvis, vault):
    jarvis.http_transport = httpx.MockTransport(server)
    run(byok.save(jarvis, "custom", "good-key", "https://one.example/v1"))
    with pytest.raises(ValueError):
        run(byok.save(jarvis, "custom", "", "https://two.example/v1"))
    with pytest.raises(ValueError):
        run(byok.save(jarvis, "custom", "good-key", "http://two.example/v1"))


def test_local_first_then_the_chosen_key_then_the_rest(jarvis, vault):
    jarvis.settings.openai_base_url, jarvis.settings.openai_model = "http://127.0.0.1:11434/v1", "jarvis-model"
    tried = []

    def net(request):
        if request.url.host == "127.0.0.1":
            tried.append("local")
            raise httpx.ConnectError("refused")  # Ollama is off
        tried.append(request.url.host)
        if request.url.host == "api.groq.com" and b"Say OK" not in request.content and not request.url.path.endswith("/models"):
            return httpx.Response(401)
        return server(request)

    jarvis.http_transport = httpx.MockTransport(net)
    for pid in ("cerebras", "groq"):
        run(byok.save(jarvis, pid, "good-key"))
        run(byok.use(jarvis, pid, "a"))  # groq is chosen last
    run(jarvis.switch_model())
    chain = jarvis.llm.providers
    assert [p.name for p in chain] == ["openai_compat", "cloud", "cloud", "offline"]
    assert "groq" in chain[1].base_url and "cerebras" in chain[2].base_url
    chain[0].transport = jarvis.http_transport
    tried.clear()
    assert run(jarvis.llm.complete("s", [{"role": "user", "content": "hi"}], [])).text == "OK"
    assert tried == ["local", "api.groq.com", "api.cerebras.ai"]  # no retries on a server that is off

    jarvis.settings.prefer = "cloud"
    run(jarvis.switch_model())
    assert jarvis.llm.primary.name == "cloud"
    byok.off(jarvis)  # off means nothing leaves for a cloud
    run(jarvis.switch_model())
    assert [p.name for p in jarvis.llm.providers] == ["openai_compat", "offline"]


def test_wake_word_off_does_no_listening_until_asked(tmp_path):
    from jarvis.listen import LocalListener

    listener = LocalListener(tmp_path, lambda *a: None, lambda *a: None)
    listener.state = "waiting"
    assert not listener.asleep()
    listener.wake_on = False
    assert listener.asleep()
    listener.push_to_talk_start()
    assert not listener.asleep()


def test_the_microphone_closes_when_nothing_needs_it(tmp_path, monkeypatch):
    from jarvis import listen

    now = [1000.0]
    monkeypatch.setattr(listen.time, "time", lambda: now[0])
    listener = listen.LocalListener(tmp_path, lambda *a: None, lambda *a: None)
    listener.state = "waiting"
    now[0] += 3600
    assert listener.mic_needed()  # wake word on: always
    listener.wake_on = False
    assert listener.mic_needed()  # just used: stays open for the next request
    now[0] += listen.MIC_LINGER + 1
    assert not listener.mic_needed()
    listener.push_to_talk_start()
    assert listener.mic_needed()
