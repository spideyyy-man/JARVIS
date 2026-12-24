"""Bring your own key: a hosted model picked in Settings. Keys live only in the OS keyring - never the database, a log,
or an API reply - and each is bound to the address it was saved for. No tool reaches this: only the user's UI does."""
from __future__ import annotations

from urllib.parse import urlsplit

import httpx

from .config import delete_secret, get_secret, store_secret, tls
from .llm.base import LLMError, LLMProvider
from .llm.providers import AnthropicProvider, OpenAICompatProvider

# id: (name, OpenAI-compatible base URL, where to get a key)
PRESETS = {
    "groq": ("Groq", "https://api.groq.com/openai/v1", "https://console.groq.com/keys"),
    "google": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "https://aistudio.google.com/app/apikey"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1", "https://openrouter.ai/keys"),
    "nvidia": ("NVIDIA NIM", "https://integrate.api.nvidia.com/v1", "https://build.nvidia.com/settings/api-keys"),
    "cerebras": ("Cerebras", "https://api.cerebras.ai/v1", "https://cloud.cerebras.ai/platform/apikeys"),
    "mistral": ("Mistral", "https://api.mistral.ai/v1", "https://console.mistral.ai/api-keys/"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com", "https://platform.deepseek.com/api_keys"),
    "sambanova": ("SambaNova", "https://api.sambanova.ai/v1", "https://cloud.sambanova.ai/apis"),
    "dahl": ("Dahl Inference", "https://inference.dahl.global/v1", "https://inference.dahl.global/"),
    "openai": ("OpenAI", "https://api.openai.com/v1", "https://platform.openai.com/api-keys"),
    "anthropic": ("Anthropic", "https://api.anthropic.com/v1", "https://console.anthropic.com/settings/keys"),
    "custom": ("Custom (OpenAI-compatible)", "", ""),
}


def _config(db) -> dict:
    cfg = db.get_setting("byok", {})
    return {"active": cfg.get("active"), "items": dict(cfg.get("items", {}))}


def _secret(pid: str) -> str:
    return f"byok:{pid}"


def _check_url(url: str) -> str:
    u = urlsplit(url.strip())
    local = u.hostname in ("127.0.0.1", "localhost", "::1")
    if not u.hostname or u.username or u.query or not (u.scheme == "https" or (u.scheme == "http" and local)):
        raise ValueError("The address must start with https:// (http:// only for this computer)")
    return url.strip().rstrip("/")


def listing(db) -> dict:
    cfg = _config(db)
    items = []
    for pid, (label, base, key_url) in PRESETS.items():
        saved = cfg["items"].get(pid, {})
        items.append({"id": pid, "label": label, "key_url": key_url, "base_url": saved.get("base_url", base),
                      "model": saved.get("model", ""), "has_key": bool(saved) and bool(get_secret(_secret(pid)))})
    return {"active": cfg["active"], "items": items}


def build(settings, pid: str, base_url: str, model: str, key: str, transport=None) -> LLMProvider:
    if pid == "anthropic":
        return AnthropicProvider(model, settings.anthropic_effort, key)
    provider = OpenAICompatProvider(base_url, model, key, transport=transport, stream=settings.openai_stream)
    # not "openai_compat": that name means "small local model" (lean prompts, one flat agent, translation)
    provider.name = "cloud"
    return provider


# who to try next when the chosen one fails: free and fast first, paid last
PRIORITY = ("cerebras", "groq", "google", "sambanova", "nvidia", "mistral", "openrouter", "dahl", "custom", "deepseek", "openai", "anthropic")


def cloud_providers(app) -> list[LLMProvider]:
    """The chosen provider, then every other saved one that has a key and a tested model. "Turn off" means no cloud at all."""
    cfg = _config(app.db)
    if not cfg["active"]:
        return []
    out = []
    for pid in sorted(cfg["items"], key=lambda p: (p != cfg["active"], PRIORITY.index(p) if p in PRIORITY else len(PRIORITY))):
        saved = cfg["items"][pid]
        key = saved.get("model") and get_secret(_secret(pid))
        if key:
            out.append(build(app.settings, pid, saved["base_url"], saved["model"], key, app.http_transport))
    return out


async def models(app, pid: str, base_url: str, key: str) -> list[str]:
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"} if pid == "anthropic" else {"Authorization": f"Bearer {key}"}
    try:
        async with httpx.AsyncClient(timeout=20, transport=app.http_transport, verify=tls()) as client:
            r = await client.get(f"{base_url}/models", headers=headers)
    except httpx.HTTPError as e:
        raise ValueError(f"Cannot reach {base_url}: {type(e).__name__}") from None
    if r.status_code >= 400:  # the body is not shown: some services repeat the key in it
        raise ValueError(f"{PRESETS[pid][0]} refused the request ({r.status_code}). Check the key.")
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
    cfg = _config(app.db)
    saved = cfg["items"].get(pid, {})
    url = _check_url(base_url) if pid == "custom" else PRESETS[pid][1]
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
    """Switch to a saved provider after one real call that offers a tool: JARVIS is useless on a model without them."""
    cfg = _config(app.db)
    saved, key = cfg["items"].get(pid), get_secret(_secret(pid))
    model = model.strip()
    if not (saved and key and model):
        raise ValueError("Save the key and choose a model first")
    provider = build(app.settings, pid, saved["base_url"], model, key, app.http_transport)
    tool = {"name": "noop", "description": "Does nothing", "input_schema": {"type": "object", "properties": {}}}
    try:
        await provider.complete("Reply with OK.", [{"role": "user", "content": "Say OK"}], [tool], None, {})
    except LLMError as e:
        raise ValueError(f"That model did not answer: {str(e).replace(key, '***')[:300]}") from None
    saved["model"], cfg["active"] = model, pid
    app.db.set_setting("byok", cfg)


def off(app) -> None:
    app.db.set_setting("byok", {**_config(app.db), "active": None})


def forget(app, pid: str) -> None:
    cfg = _config(app.db)
    cfg["items"].pop(pid, None)
    if cfg["active"] == pid:
        cfg["active"] = None
    app.db.set_setting("byok", cfg)
    delete_secret(_secret(pid))
