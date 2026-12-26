"""The user's own API keys: which services can be connected, and which AI answers when several are. Keys live only in the
OS keyring - never the database, a log, or an API reply - and each is bound to the address it was saved for. No tool reaches
this: only the user's UI does."""
from __future__ import annotations

import asyncio
import importlib
import re
import time
from urllib.parse import urlsplit

import httpx

from .config import delete_secret, get_secret, store_secret, tls
from .llm.base import LLMError, LLMProvider
from .llm.providers import AnthropicProvider, OpenAICompatProvider

# Listed in the order they are tried before their real speed is known. "picks": models to try first when a key is connected,
# as parts of a model name. "learns": free requests may be used to train models (their own terms). "free": it has a lasting free plan. "per_day": free requests a day, where the service says so.
# Checked 2026-12-26: every address answers. GitHub Models is not here: it was shut down in July 2026.
PRESETS: dict[str, dict] = {
    "groq": dict(label="Groq", url="https://api.groq.com/openai/v1", key_url="https://console.groq.com/keys", free=True, per_day=1000, prefix=["gsk_"],
                 about="Very fast answers. The best first key.", cost="Free, about 1,000 requests a day", picks=["gpt-oss-120b", "qwen3", "gpt-oss-20b"]),
    "cerebras": dict(label="Cerebras", url="https://api.cerebras.ai/v1", key_url="https://cloud.cerebras.ai/platform/apikeys", free=True, prefix=["csk-"],
                     about="Very fast answers, a few at a time.", cost="Free, about 5 requests a minute", picks=["gpt-oss-120b", "glm", "qwen"]),
    "google": dict(label="Google Gemini", url="https://generativelanguage.googleapis.com/v1beta/openai", key_url="https://aistudio.google.com/app/apikey",
                   free=True, prefix=["AIza"], about="Good at long pages and Tamil.", cost="Free with limits", learns=True,
                   picks=["gemini-3.8-flash", "gemini-3.6-flash", "flash-lite", "flash"]),
    "nvidia": dict(label="NVIDIA NIM", url="https://integrate.api.nvidia.com/v1", key_url="https://build.nvidia.com/settings/api-keys", free=True,
                   prefix=["nvapi-"], about="Many open models behind one key.", cost="Free with a developer account",
                   picks=["nemotron-3.5-lightning", "nemotron-3-ultra", "glm-5.3-flash", "qwen4"]),
    "openrouter": dict(label="OpenRouter", url="https://openrouter.ai/api/v1", key_url="https://openrouter.ai/keys", free=True, per_day=50, prefix=["sk-or-"],
                       about="One key for models from many companies.", cost="Free models, about 50 requests a day", learns=True,
                       picks=["nemotron-3.5-lightning:free", "gemma-4-31b-it:free", "openrouter/free"]),
    "mistral": dict(label="Mistral", url="https://api.mistral.ai/v1", key_url="https://console.mistral.ai/api-keys", free=True, prefix=[],
                    about="European models, good at writing.", cost="Free with limits", learns=True,
                    picks=["mistral-medium-latest", "mistral-medium", "mistral-small-latest"]),
    "zai": dict(label="Z.ai", url="https://api.z.ai/api/paas/v4", key_url="https://z.ai/manage-apikey/apikey-list", free=True, prefix=[],
                about="GLM models from Zhipu.", cost="GLM Flash is free, one request at a time", picks=["glm-4.7-flash"]),
    "cohere": dict(label="Cohere", url="https://api.cohere.ai/compatibility/v1", key_url="https://dashboard.cohere.com/api-keys", free=True, prefix=[],
                   about="Command models, good with documents.", cost="Free trial key, about 1,000 requests a month",
                   picks=["command-a-plus", "command-a-03", "command-a"]),
    "sambanova": dict(label="SambaNova", url="https://api.sambanova.ai/v1", key_url="https://cloud.sambanova.ai/apis", prefix=[],
                      about="Fast open models.", cost="See their site for free limits", picks=["gpt-oss-120b", "gemma-4"]),
    "huggingface": dict(label="Hugging Face", url="https://router.huggingface.co/v1", key_url="https://huggingface.co/settings/tokens", prefix=["hf_"],
                        about="Nearly every open model.", cost="A little free credit, then paid", picks=["gpt-oss-120b", "qwen4-35b"]),
    "dahl": dict(label="Dahl Inference", url="https://inference.dahl.global/v1", key_url="https://inference.dahl.global/", prefix=[],
                 about="MiniMax, DeepSeek and GLM models.", cost="Needs tokens on your account", picks=["minimax", "deepseek", "glm"]),
    "deepseek": dict(label="DeepSeek", url="https://api.deepseek.com", key_url="https://platform.deepseek.com/api_keys", prefix=[],
                     about="Strong thinking at a low price.", cost="Paid", picks=["deepseek-chat", "flash"]),
    "moonshot": dict(label="Kimi", url="https://api.moonshot.ai/v1", key_url="https://platform.kimi.ai/console/api-keys", prefix=[],
                     about="Long documents and long tasks.", cost="Paid", picks=["kimi-k3", "kimi-k2"]),
    "together": dict(label="Together AI", url="https://api.together.xyz/v1", key_url="https://api.together.ai/settings/api-keys", prefix=[],
                     about="Open models at low prices.", cost="Paid", picks=["gpt-oss-120b", "gpt-oss-20b"]),
    "xai": dict(label="Grok", url="https://api.x.ai/v1", key_url="https://console.x.ai/", prefix=["xai-"], about="Grok models from xAI.", cost="Paid", picks=["grok"]),
    "openai": dict(label="OpenAI", url="https://api.openai.com/v1", key_url="https://platform.openai.com/api-keys", prefix=["sk-proj-"],
                   about="The GPT models behind ChatGPT.", cost="Paid. A ChatGPT plan does not include it", picks=["gpt-5.5-mini", "gpt-5.4-mini", "gpt-5-mini", "gpt-4.1-mini"]),
    "anthropic": dict(label="Claude", url="https://api.anthropic.com/v1", key_url="https://platform.claude.com/settings/keys", prefix=["sk-ant-"],
                      about="Careful with long and difficult work.", cost="Paid. A Claude plan does not include it", picks=["claude-sonnet-5", "claude-sonnet"]),
    "custom": dict(label="Another service", url="", key_url="", prefix=[], about="Any service that works like OpenAI's: LM Studio, vLLM, a proxy.", cost="", picks=[]),
}
MODES = ("auto", "local", "cloud", "off")
NOT_CHAT = re.compile(r"embed|rerank|whisper|tts|speech|audio|image|video|veo|lyria|guard|safety|moderation|ocr|transcri|realtime|live|reward|parse|translat|clip|robotics", re.I)


def _config(app) -> dict:
    cfg = app.db.get_setting("byok", {})
    default = "cloud" if app.settings.prefer == "cloud" else "auto"
    return {"mode": cfg.get("mode", default), "first": cfg.get("first"), "items": dict(cfg.get("items", {}))}


def choice(app) -> str:
    return _config(app)["mode"]


def _use(app) -> dict:
    """What each service did lately: {id: {day, n, ms, problem}}. Counts and times only, never words."""
    return app.db.get_setting("byok_use", {})


def _secret(pid: str) -> str:
    return f"byok:{pid}"


def _check_url(url: str) -> str:
    u = urlsplit(url.strip())
    local = u.hostname in ("127.0.0.1", "localhost", "::1")
    if not u.hostname or u.username or u.query or not (u.scheme == "https" or (u.scheme == "http" and local)):
        raise ValueError("The address must start with https:// (http:// only for this computer)")
    return url.strip().rstrip("/")


def build(settings, pid: str, base_url: str, model: str, key: str, transport=None) -> LLMProvider:
    if pid == "anthropic":
        provider = AnthropicProvider(model, settings.anthropic_effort, key)
        provider.client = provider.client.with_options(timeout=httpx.Timeout(45, connect=10), max_retries=0)  # the router moves on instead
    else:
        provider = OpenAICompatProvider(base_url, model, key, transport=transport, stream=settings.openai_stream)
        # not "openai_compat": that name means "small local model" (lean prompts, one flat agent, translation)
        provider.name, provider.patience = "cloud", 45.0
    provider.pid, provider.label = pid, PRESETS[pid]["label"]
    return provider


def cloud_providers(app) -> list[LLMProvider]:
    """Every saved key that has a tested model, best first. None in "only this computer"."""
    cfg = _config(app)
    if cfg["mode"] == "off":
        return []
    out = []
    for pid, saved in cfg["items"].items():
        key = pid in PRESETS and saved.get("model") and get_secret(_secret(pid))
        if key:
            out.append(build(app.settings, pid, saved["base_url"], saved["model"], key, app.http_transport))
    return ranked(app, out, hard=False)


# -- which AI answers ---------------------------------------------------------------------------------------------------
BIG_JOB = re.compile(r"\b(write|draft|essay|report|article|letter|explain|analy[sz]e|compare|research|summari[sz]e|plan|design|code|program|script|debug|fix|refactor|"
                     r"prove|solve|step by step|in detail|pros and cons|strategy|review)\b|விளக்க|எழுது|கட்டுரை|ஒப்பிட|திட்டம்", re.I)


def is_big(text: str) -> bool:
    """A job for a stronger model: long, or asking for writing, thinking or code. Rules, not a model: this must cost no time."""
    words = len(text.split())
    return words > 45 or (words > 4 and bool(BIG_JOB.search(text)))


def strength(model: str) -> int:
    """1 small, 2 middle, 3 large, read from the model's name (its size in billions, or the maker's own word for it)."""
    m = model.lower()
    if re.search(r"(?<!ge)mini\b|nano|lite|haiku|small|\b1?\db\b", m):
        return 1
    return 3 if re.search(r"opus|sonnet|\bpro\b|ultra|large|medium|super|\b(1[0-9]{2}|[2-9]\d{2})b", m) else 2


def ranked(app, providers: list, hard: bool) -> list:
    """Not resting, the user's first choice, free before paid, limit not nearly used up, strong (big jobs only), fast. Speed is what this computer measured; until then, the place in PRESETS."""
    cfg, use, today, places = _config(app), _use(app), time.strftime("%Y-%m-%d"), list(PRESETS)
    router = getattr(app, "llm", None)

    def key(p):
        pid = getattr(p, "pid", "anthropic")
        u, preset, place = use.get(pid, {}), PRESETS[pid], places.index(pid)
        near = bool(preset.get("per_day")) and u.get("day") == today and u.get("n", 0) >= 0.9 * preset["per_day"]
        speed = round(u["ms"] / 500) if u.get("ms") else 2 + place // 3  # half-second steps, so small differences don't shuffle the order
        return (bool(router and router.rest_left(p)), pid != cfg["first"], not preset.get("free"), near, -strength(p.model) if hard else 0, speed, place)

    return sorted(providers, key=key)


async def plan(app, hard: bool) -> tuple[list, bool] | None:
    """The order for one request, or None to keep the usual one. Automatic: the model on this computer takes everyday
    requests while it is loaded and memory is not full; big jobs, and everything while it sleeps, go to the best key."""
    chain, mode = app.llm.providers, _config(app)["mode"]
    cloud = [p for p in chain if p.name in ("cloud", "anthropic")]
    local = [p for p in chain if p.name == "openai_compat"]
    if not cloud or app.settings.llm_provider == "anthropic":
        return None
    here = mode == "local" or (mode == "auto" and not hard and bool(local) and not app.care.hold_model() and await local[0].loaded())
    rest = [p for p in chain if p not in cloud and p not in local]
    cloud = ranked(app, cloud, hard)
    return ([*local, *cloud] if here else [*cloud, *local]) + rest, hard


PROBLEMS = {401: "The key was refused. Paste a new one.", 402: "No credit left on this account.", 403: "The key was refused. Paste a new one.",
            404: "This model is gone. Choose another.", 413: "The request was too long for its limit.", 429: "Its limit is used up for now."}


def note(app, provider, seconds: float, error: Exception | None) -> None:
    """After every call: count it, learn the speed, keep the reason of a failure in our own words (some services repeat the key)."""
    pid = getattr(provider, "pid", None)
    if not pid:
        return
    use, today = _use(app), time.strftime("%Y-%m-%d")
    u = use.setdefault(pid, {})
    if u.get("day") != today:
        u.update(day=today, n=0)
    if error is None:
        u["n"], u["problem"] = u["n"] + 1, ""
        u["ms"] = max(1, round(seconds * 1000 if not u.get("ms") else 0.7 * u["ms"] + 300 * seconds))  # 0 would read as "not measured"
    else:
        u["problem"] = PROBLEMS.get(getattr(error, "status", 0), "It did not answer.")
    app.db.set_setting("byok_use", use)


async def listing(app) -> dict:
    cfg, use, today = _config(app), _use(app), time.strftime("%Y-%m-%d")
    live = {getattr(p, "pid", ""): p for p in app.llm.providers}
    items = []
    for pid, preset in PRESETS.items():
        saved, u = cfg["items"].get(pid, {}), use.get(pid, {})
        items.append({"id": pid, **{k: preset[k] for k in ("label", "about", "cost", "key_url", "prefix")}, "free": bool(preset.get("free")), "learns": bool(preset.get("learns")),
                      "per_day": preset.get("per_day"), "base_url": saved.get("base_url", preset["url"]), "model": saved.get("model", ""),
                      "has_key": bool(saved) and bool(get_secret(_secret(pid))), "today": u.get("n", 0) if u.get("day") == today else 0,
                      "ms": u.get("ms"), "problem": u.get("problem", ""), "rest": round(app.llm.rest_left(live[pid])) if pid in live else 0})
    local = next((p for p in app.llm.providers if p.name == "openai_compat"), None)
    line = {}
    for name, hard in (("quick", False), ("big", True)):
        order = await plan(app, hard)
        line[name] = [getattr(p, "pid", p.name) for p in (order[0] if order else app.llm.providers)]
    return {"mode": cfg["mode"], "first": cfg["first"], "items": items, "line": line,
            "local": {"model": local.model, "loaded": await local.loaded()} if local else None}


def choose(app, mode: str | None = None, first: str | None = None) -> None:
    """mode: one of MODES. first: the key to try before the others; "" leaves it to Spideyy."""
    cfg = _config(app)
    if mode is not None:
        if mode not in MODES:
            raise ValueError("Unknown choice")
        cfg["mode"] = mode
    if first is not None:
        if first and first not in cfg["items"]:
            raise ValueError("Connect it first")
        cfg["first"] = first or None
    app.db.set_setting("byok", cfg)


# -- keys ---------------------------------------------------------------------------------------------------------------
async def models(app, pid: str, base_url: str, key: str) -> list[str]:
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"} if pid == "anthropic" else {"Authorization": f"Bearer {key}"}
    try:
        async with httpx.AsyncClient(timeout=20, transport=app.http_transport, verify=tls()) as client:
            r = await client.get(f"{base_url}/models", headers=headers)
    except httpx.HTTPError as e:
        raise ValueError(f"Cannot reach {base_url}: {type(e).__name__}") from None
    if r.status_code >= 400:  # the body is not shown: some services repeat the key in it
        raise ValueError(f"{PRESETS[pid]['label']} refused the request ({r.status_code}). Check the key.")
    try:
        data = r.json()
        rows = data.get("data", []) if isinstance(data, dict) else data
        return sorted(str(m["id"]).removeprefix("models/") for m in rows)
    except (ValueError, KeyError, TypeError):
        raise ValueError("The service did not send a model list") from None


async def save(app, pid: str, key: str = "", base_url: str = "") -> list[str]:
    """Check the key by listing its models, then keep it."""
    if pid not in PRESETS:
        raise ValueError("Unknown provider")
    cfg = _config(app)
    saved = cfg["items"].get(pid, {})
    url = _check_url(base_url) if pid == "custom" else PRESETS[pid]["url"]
    key = key.strip()
    if not key:
        if saved.get("base_url") != url:  # never send a stored key to a new address
            raise ValueError("Enter the API key")
        key = get_secret(_secret(pid)) or ""
    if not key:
        raise ValueError("Enter the API key")
    found = await models(app, pid, url, key)
    if not store_secret(_secret(pid), key):
        raise ValueError("Windows would not store the key securely, so it was not saved")
    cfg["items"][pid] = {"base_url": url, "model": saved.get("model", "")}
    app.db.set_setting("byok", cfg)
    return found


async def use(app, pid: str, model: str) -> None:
    """Take a model into use after one real call that offers a tool: JARVIS is useless on a model without them."""
    cfg = _config(app)
    saved, key = cfg["items"].get(pid), get_secret(_secret(pid))
    model = model.strip()
    if not (saved and key and model):
        raise ValueError("Save the key and choose a model first")
    provider = build(app.settings, pid, saved["base_url"], model, key, app.http_transport)
    tool = {"name": "noop", "description": "Does nothing", "input_schema": {"type": "object", "properties": {}}}
    t0 = time.monotonic()
    try:
        await provider.complete("Reply with OK.", [{"role": "user", "content": "Say OK"}], [tool], None, {})
    except LLMError as e:
        if e.status in (401, 403):  # 403 can also mean "not this model": connect() tries the others first
            raise KeyRefused(f"{PRESETS[pid]['label']} refused this key ({e.status}). Copy it again from their page.") from None
        raise ValueError(f"That model did not answer: {str(e).replace(key, '***')[:300]}") from None
    saved["model"] = model
    app.db.set_setting("byok", cfg)
    note(app, provider, time.monotonic() - t0, None)


class KeyRefused(ValueError):
    pass


def suggest(pid: str, found: list[str]) -> list[str]:
    """Models to try for a new key, best first. For a paid service only the named ones: never a random, expensive one."""
    chat = [m for m in found if not NOT_CHAT.search(m)]
    picks = PRESETS[pid]["picks"]
    out = [min(hits, key=len) for p in picks if (hits := [m for m in chat if p in m.lower()])]
    if not out:
        out = picks if PRESETS[pid].get("free") else chat[:2] if pid == "custom" else []
    return list(dict.fromkeys(out))[:3]


async def connect(app, pid: str, key: str = "", base_url: str = "") -> dict:
    """Save a key and take the first suggested model that answers. A refused key is not kept: several services list their
    models for any key, so only a real call tells. Returns {models, model, note}."""
    if pid == "anthropic":
        await asyncio.to_thread(importlib.import_module, "anthropic")  # ~10 s the first time on the owner's laptop
    found = await save(app, pid, key, base_url)
    old, problem, refused = _config(app)["items"][pid].get("model", ""), "", None
    for model in dict.fromkeys([*([old] if old else []), *suggest(pid, found)]):
        try:
            await use(app, pid, model)
            return {"models": found, "model": model, "note": f"{PRESETS[pid]['label']} is connected and answered a test."}
        except KeyRefused as e:
            refused = e
        except ValueError as e:
            problem = str(e)
    if refused and not problem:  # every model said no: it is the key
        if key:
            forget(app, pid)
        raise refused
    return {"models": found, "model": "", "note": f"The key is saved, but no model is in use yet. Choose one below. {problem}".strip()}


def forget(app, pid: str) -> None:
    cfg = _config(app)
    cfg["items"].pop(pid, None)
    if cfg["first"] == pid:
        cfg["first"] = None
    app.db.set_setting("byok", cfg)
    app.db.set_setting("byok_use", {k: v for k, v in _use(app).items() if k != pid})
    delete_secret(_secret(pid))
