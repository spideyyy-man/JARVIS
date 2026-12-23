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
