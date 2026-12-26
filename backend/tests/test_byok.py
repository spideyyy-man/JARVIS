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
    assert [(p.name, p.model) for p in jarvis.llm.providers][:1] == [("cloud", "a")]
    assert jarvis.llm.providers[-1].name == "offline" and jarvis.root_agent() == "orchestrator"
    assert "good-key" not in json.dumps(run(byok.listing(jarvis))) + json.dumps(jarvis.db.get_setting("byok"))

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


def chain_of(jarvis, vault, net, *pids):
    """Connected keys behind a made-up network, next to a local model whose /api/ps answer the test controls."""
    jarvis.settings.openai_base_url, jarvis.settings.openai_model = "http://127.0.0.1:11434/v1", "jarvis-model"
    jarvis.http_transport = httpx.MockTransport(net)
    for pid in pids:
        run(byok.save(jarvis, pid, "good-key"))
        run(byok.use(jarvis, pid, "a"))
    run(jarvis.switch_model())
    jarvis.llm.local.transport = jarvis.http_transport


def names(jarvis, hard=False):
    order = run(byok.plan(jarvis, hard))
    return [getattr(p, "pid", p.name) for p in (order[0] if order else jarvis.llm.providers)]


def test_order_of_the_saved_keys_and_the_four_choices(jarvis, vault):
    tried = []

    def net(request):
        if request.url.host == "127.0.0.1":
            tried.append("local")
            raise httpx.ConnectError("refused")  # Ollama is off
        tried.append(request.url.host)
        if request.url.host == "api.groq.com" and b"Say OK" not in request.content and not request.url.path.endswith("/models"):
            return httpx.Response(401)
        return server(request)

    chain_of(jarvis, vault, net, "cerebras", "groq")
    byok.choose(jarvis, first="groq")
    run(jarvis.switch_model())
    jarvis.llm.local.transport = jarvis.http_transport
    assert [p.name for p in jarvis.llm.providers] == ["openai_compat", "cloud", "cloud", "offline"]
    tried.clear()
    assert run(jarvis.llm.complete("s", [{"role": "user", "content": "hi"}], [])).text == "OK"
    assert tried == ["local", "api.groq.com", "api.cerebras.ai"]  # no retries on a server that is off
    item = next(i for i in run(byok.listing(jarvis))["items"] if i["id"] == "groq")
    assert "refused" in item["problem"] and item["rest"] > 3000  # a refused key is left alone for an hour

    byok.choose(jarvis, mode="cloud")
    run(jarvis.switch_model())
    assert jarvis.llm.primary.name == "cloud"
    byok.choose(jarvis, mode="off")  # off means nothing leaves for a cloud
    run(jarvis.switch_model())
    assert [p.name for p in jarvis.llm.providers] == ["openai_compat", "offline"]
    with pytest.raises(ValueError):
        byok.choose(jarvis, mode="everything")
    with pytest.raises(ValueError):
        byok.choose(jarvis, first="openai")


def test_automatic_uses_the_local_model_only_while_it_is_awake(jarvis, vault, monkeypatch):
    awake = []

    def net(request):
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "jarvis-model:latest"}] if awake else []})
        return server(request)

    chain_of(jarvis, vault, net, "groq")
    full = [False]
    monkeypatch.setattr(jarvis.care, "hold_model", lambda: full[0])
    assert names(jarvis) == ["groq", "openai_compat", "offline"]  # asleep: loading it takes a minute
    awake.append(1)
    assert names(jarvis) == ["openai_compat", "groq", "offline"]
    assert names(jarvis, hard=True) == ["groq", "openai_compat", "offline"]
    full[0] = True
    assert names(jarvis)[0] == "groq"
    byok.choose(jarvis, mode="local")
    assert names(jarvis, hard=True)[0] == "openai_compat"


def test_ranking_is_free_then_strong_for_big_jobs_then_fast(jarvis, vault):
    chain_of(jarvis, vault, server, "openai", "groq", "google", "openrouter")
    cfg = jarvis.db.get_setting("byok")
    for pid, model in (("openai", "gpt-5.5"), ("groq", "gpt-oss-20b"), ("google", "gemini-3-pro"), ("openrouter", "x:free")):
        cfg["items"][pid]["model"] = model
    jarvis.db.set_setting("byok", cfg)
    today = byok.time.strftime("%Y-%m-%d")
    jarvis.db.set_setting("byok_use", {"groq": {"ms": 4000}, "google": {"ms": 900}, "openrouter": {"ms": 300, "day": today, "n": 48}, "openai": {"ms": 200}})
    run(jarvis.switch_model())
    clouds = lambda hard: [n for n in names(jarvis, hard) if n in byok.PRESETS]
    assert clouds(False) == ["google", "groq", "openrouter", "openai"]  # openrouter's 50 a day are nearly gone; paid last
    assert clouds(True)[0] == "google"
    byok.choose(jarvis, first="openai")
    assert clouds(False)[0] == "openai"
    assert [byok.strength(m) for m in ("gpt-oss-120b", "llama-3.1-8b-instant", "claude-sonnet-5", "gemini-3.5-flash-lite", "command-a-111b", "gemma-4-31b-it")] == [3, 1, 3, 1, 3, 2]


def test_a_used_up_limit_moves_on_at_once_and_rests(jarvis, vault):
    calls, events = [], []

    def net(request):
        if request.url.host == "api.groq.com" and b"Say OK" not in request.content and not request.url.path.endswith("/models"):
            calls.append("groq")
            return httpx.Response(429, headers={"retry-after": "900"}, text="limit")
        return server(request)

    chain_of(jarvis, vault, net, "groq", "google")
    byok.note(jarvis, jarvis.llm.providers[1], 0.0, None)
    assert all(u["ms"] >= 1 for u in jarvis.db.get_setting("byok_use").values())  # an instant answer still counts as measured
    byok.choose(jarvis, mode="cloud")
    run(jarvis.switch_model())
    jarvis.llm.on_event = lambda t, **d: (events.append(d), jarvis._llm_event(t, **d))
    for _ in range(2):
        assert run(jarvis.llm.complete("s", [{"role": "user", "content": "hi"}], [])).text == "OK"
    assert calls == ["groq"] and events[0]["quiet"] and events[0]["next_label"] == "Google Gemini"  # one try, no waiting, no alarm
    assert not jarvis.db.one("SELECT id FROM notifications WHERE title LIKE 'Language model%'")
    assert names(jarvis)[:2] == ["google", "groq"] and 800 < jarvis.llm.rest_left(run(byok.plan(jarvis, False))[0][1]) <= 900


def test_connecting_picks_a_model_that_answers_and_drops_a_refused_key(jarvis, vault):
    def net(request):
        if request.url.path.endswith("/models"):  # like OpenRouter: the list comes for any key
            return httpx.Response(200, json={"data": [{"id": m} for m in ("whisper-large", "openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b")]})
        if b"gpt-oss-120b" in request.content:
            return httpx.Response(404, text="gone")
        return server(request)

    jarvis.http_transport = httpx.MockTransport(net)
    done = run(byok.connect(jarvis, "groq", "good-key"))
    assert done["model"] == "qwen/qwen3.8-27b" and "connected" in done["note"]
    with pytest.raises(ValueError, match="refused"):
        run(byok.connect(jarvis, "openrouter", "bad-key"))
    assert list(vault) == ["byok:groq"]
    assert byok.suggest("openai", ["gpt-9-huge", "sora-video"]) == []  # never a random paid model
    assert run(byok.connect(jarvis, "together", "good-key"))["model"] == "openai/gpt-oss-20b"


def test_everyday_requests_to_a_hosted_model_use_one_agent_big_jobs_the_team(jarvis, vault):
    chain_of(jarvis, vault, server, "groq")
    byok.choose(jarvis, mode="cloud")
    run(jarvis.switch_model())
    jarvis.db.set_setting("fast_path", False)
    assert byok.is_big("write a detailed report about solar power") and not byok.is_big("who won the match") and not byok.is_big("explain this")
    run(jarvis.chat("who won the match yesterday", "c-small"))
    run(jarvis.chat("write a detailed report about solar power", "c-big"))
    agent = lambda c: jarvis.db.one("SELECT agent FROM tasks WHERE conversation_id=? AND parent_id IS NULL", (c,))["agent"]
    assert (agent("c-small"), agent("c-big")) == ("assistant", "orchestrator")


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
