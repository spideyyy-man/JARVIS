"""Runtime configuration. Everything comes from environment variables (or a .env file);
nothing secret is ever hardcoded or written to the database."""
from __future__ import annotations

import locale
import functools
import os
import re
import secrets
from dataclasses import dataclass, field

import httpx
from pathlib import Path


def _dotenv_value(raw: str) -> str:
    """The value part of a KEY=VALUE line. A quoted value is taken verbatim; an unquoted one ends at
    an inline comment (whitespace then '#'), so `KEY=12   # note` gives '12' and `KEY=   # note` gives ''."""
    value = raw.strip()
    if value[:1] in ('"', "'"):
        end = value.find(value[0], 1)
        if end > 0:
            return value[1:end]
    if value.startswith("#"):
        return ""
    return re.split(r"\s+#", value, maxsplit=1)[0].rstrip()


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, inline comments allowed, existing environment wins."""
    if not path.is_file():
        return
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:  # Windows PowerShell 5.1 Set-Content writes the ANSI code page
        text = data.decode(locale.getpreferredencoding(False), errors="replace")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), _dotenv_value(value))


def _paths(value: str) -> list[Path]:
    return [Path(p).expanduser().resolve() for p in value.split(os.pathsep) if p.strip()]


@dataclass
class Settings:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8765
    # LLM
    llm_provider: str = "auto"  # auto | anthropic | openai_compat | offline
    prefer: str = "local"  # local: the local model, then saved cloud keys. cloud: the keys first
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "medium"
    openai_base_url: str = ""
    openai_model: str = ""
    max_agent_steps: int = 12
    swarm_concurrency: int = 0  # agents of one swarm running at once; 0 = 1 for a local model, 4 otherwise
    agent_mode: str = "auto"  # auto | team | flat. flat = one agent with every tool (fewer model calls; best for slow local models)
    max_tools: int = 12  # tool definitions shown to a (non-offline) model per step; 0 = all
    llm_timeout: float = 300.0  # seconds per model call before failing over
    openai_stream: bool = True
    # Ollama: how long the model stays loaded after a request ("2h"; "-1" = until Ollama stops). JARVIS re-warms it while running.
    openai_keep_alive: str = ""
    openai_max_tokens: int = 1024  # longest reply from a local model, in tokens (0 = no cap)
    # "none" switches a thinking model's hidden reasoning off (Qwen 3.5 on this laptop: 75 s -> 1.8 s for one answer);
    # "low"/"medium"/"high" set how much it thinks; "" = the model's own default
    openai_reasoning: str = ""
    # Tamil (and other Indian-language) requests to a local model go through English with a translation model
    # (see translate.py). Empty dir = <data_dir>/models/nllb-200-distilled-600M-ct2-int8.
    translate_via_english: bool = True
    tamil_style: str = "spoken"  # Tamil replies: spoken (how people talk) | formal (written Tamil)
    translator_dir: Path | None = None
    # Files JARVIS may see at all. Reads outside these roots are refused.
    allowed_roots: list[Path] = field(default_factory=list)
    # Folders inside those roots JARVIS must never read, list or search (e.g. private account storage).
    blocked_paths: list[Path] = field(default_factory=list)
    # Research
    search_provider: str = "duckduckgo"  # duckduckgo | wikipedia
    # Voice (server-side providers are optional; the browser handles voice by default)
    stt_provider: str = "browser"
    tts_provider: str = "browser"
    voice_base_url: str = ""
    wake_word: str = "spideyy"
    stt_model: str = "whisper-1"
    listen_on_start: bool = False  # set by the desktop app: run the offline listener (tests and the bare server do not)
    watch_agents: bool = False  # set by the desktop app: scan for AI agents working on projects (workspace.py); tests do not
    stt_local_model: str = "small"  # offline listener (listen.py): the bigger multilingual model (English second opinions)
    stt_tamil_model: str = "shruti-tamil"  # lightweight Tamil-English code-switch STT; Tamil Whisper remains the fallback
    local_tts: str = "piper"  # voice for spoken replies: piper (natural, fast) | kokoro (most natural, slow here) | windows
    piper_voice: str = "en_US-lessac-medium"
    kokoro_voice: str = "af_heart"
    stt_english_model: str = "base.en"  # offline listener: writes English (with JARVIS's vocabulary); "" = use stt_fast_model
    stt_fast_model: str = "base"  # offline listener: hears the language and writes English (fast); same as local = one model
    tts_model: str = "tts-1"
    tts_voice: str = "alloy"
    # Image generation (optional, local): automatic1111 | openai_compat | none
    image_provider: str = "none"
    image_base_url: str = ""
    image_model: str = ""
    # Calendar (comma-separated .ics files or URLs) and email (IMAP/SMTP)
    calendar_ics: str = ""
    email_address: str = ""
    imap_host: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    # Embeddings
    embedder: str = "hashing"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "jarvis.db"

    @property
    def trash_dir(self) -> Path:
        return self.data_dir / "trash"

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "images"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    def connector_key(self) -> str:
        """Key for the JARVIS Connector browser extension: it opens /ws/connector and nothing else."""
        path = self.data_dir / "connector_key"
        if not path.exists():
            path.write_text("jc_" + secrets.token_urlsafe(24))
            path.chmod(0o600)
        return path.read_text().strip()

    def api_token(self) -> str:
        """Per-install token protecting the local API from other origins/processes."""
        env = os.environ.get("JARVIS_API_TOKEN")
        if env:
            return env
        path = self.data_dir / "api_token"
        if not path.exists():
            path.write_text(secrets.token_urlsafe(32))
            path.chmod(0o600)
        return path.read_text().strip()


def load_settings(env_file: Path | None = None) -> Settings:
    if env_file is not None:
        dotenv_path = env_file
    else:
        cwd_env = Path.cwd() / ".env"
        project_env = Path(__file__).resolve().parents[2] / ".env"
        dotenv_path = cwd_env if cwd_env.is_file() else project_env
    _load_dotenv(dotenv_path)

    def env(key: str, default: str) -> str:
        """A blank value (`KEY=` in .env, as .env.example ships) means "use the default", not "empty"."""
        return os.environ.get(key, "").strip() or default

    data_dir = Path(env("JARVIS_DATA_DIR", "~/.jarvis")).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    s = Settings(
        data_dir=data_dir,
        host=env("JARVIS_HOST", "127.0.0.1"),
        port=int(env("JARVIS_PORT", "8765")),
        llm_provider=env("JARVIS_LLM_PROVIDER", "auto"),
        prefer=env("JARVIS_PREFER", "local"),
        anthropic_model=env("JARVIS_ANTHROPIC_MODEL", "claude-opus-5-5"),
        anthropic_effort=env("JARVIS_ANTHROPIC_EFFORT", "medium"),
        openai_base_url=env("JARVIS_OPENAI_BASE_URL", ""),
        openai_model=env("JARVIS_OPENAI_MODEL", ""),
        max_agent_steps=int(env("JARVIS_MAX_AGENT_STEPS", "12")),
        agent_mode=env("JARVIS_AGENT_MODE", "auto"),
        swarm_concurrency=int(env("JARVIS_SWARM_CONCURRENCY", "0")),
        max_tools=int(env("JARVIS_MAX_TOOLS", "12")),
        llm_timeout=float(env("JARVIS_LLM_TIMEOUT", "300")),
        openai_stream=env("JARVIS_OPENAI_STREAM", "1") != "0",
        openai_max_tokens=int(env("JARVIS_OPENAI_MAX_TOKENS", "1024")),
        openai_reasoning=env("JARVIS_OPENAI_REASONING", "").strip().lower(),
        translate_via_english=env("JARVIS_TRANSLATE_VIA_ENGLISH", "1") != "0",
        tamil_style=env("JARVIS_TAMIL_STYLE", "spoken"),
        translator_dir=Path(env("JARVIS_TRANSLATOR_DIR", str(data_dir / "models" / "nllb-200-distilled-600M-ct2-int8"))).expanduser(),
        openai_keep_alive=env("JARVIS_OPENAI_KEEP_ALIVE", "2h" if ":11434" in env("JARVIS_OPENAI_BASE_URL", "") else ""),
        allowed_roots=_paths(env("JARVIS_ALLOWED_ROOTS", str(Path.home()))),
        blocked_paths=_paths(env("JARVIS_BLOCKED_PATHS", "")),
        search_provider=env("JARVIS_SEARCH_PROVIDER", "duckduckgo"),
        stt_provider=env("JARVIS_STT_PROVIDER", "browser"),
        tts_provider=env("JARVIS_TTS_PROVIDER", "browser"),
        voice_base_url=env("JARVIS_VOICE_BASE_URL", ""),
        wake_word=env("JARVIS_WAKE_WORD", "spideyy"),
        embedder=env("JARVIS_EMBEDDER", "hashing"),
        stt_model=env("JARVIS_STT_MODEL", "whisper-1"),
        stt_local_model=env("JARVIS_STT_LOCAL_MODEL", "small"),
        stt_tamil_model=env("JARVIS_STT_TAMIL_MODEL", "shruti-tamil"),
        stt_fast_model=env("JARVIS_STT_FAST_MODEL", "base"),
        stt_english_model=env("JARVIS_STT_ENGLISH_MODEL", "base.en"),
        local_tts=env("JARVIS_LOCAL_TTS", "piper"), piper_voice=env("JARVIS_PIPER_VOICE", "en_US-lessac-medium"),
        kokoro_voice=env("JARVIS_KOKORO_VOICE", "af_heart"),
        tts_model=env("JARVIS_TTS_MODEL", "tts-1"),
        tts_voice=env("JARVIS_TTS_VOICE", "alloy"),
        image_provider=env("JARVIS_IMAGE_PROVIDER", "none"),
        image_base_url=env("JARVIS_IMAGE_BASE_URL", ""),
        image_model=env("JARVIS_IMAGE_MODEL", ""),
        calendar_ics=env("JARVIS_CALENDAR_ICS", ""),
        email_address=env("JARVIS_EMAIL_ADDRESS", ""),
        imap_host=env("JARVIS_IMAP_HOST", ""),
        smtp_host=env("JARVIS_SMTP_HOST", ""),
        smtp_port=int(env("JARVIS_SMTP_PORT", "587")),
    )
    for d in (s.trash_dir, s.reports_dir, s.images_dir):
        d.mkdir(parents=True, exist_ok=True)
    return s


@functools.lru_cache(maxsize=1)
def tls():
    """The certificate store, read once. httpx re-reads it for every new client: 2 to 29 s per model call measured on
    the owner's loaded laptop, under 1 ms when shared."""
    return httpx.create_ssl_context()


def get_secret(name: str) -> str | None:
    """Secrets resolve from the environment first, then the OS keyring. Never from the DB."""
    value = os.environ.get(name)
    if value:
        return value
    try:
        import keyring

        return keyring.get_password("jarvis", name)
    except Exception:
        return None


def delete_secret(name: str) -> None:
    try:
        import keyring

        keyring.delete_password("jarvis", name)
    except Exception:  # noqa: BLE001 - nothing stored, or no keyring
        pass


def store_secret(name: str, value: str) -> bool:
    """Store in the OS keyring. Returns False (and stores nothing) when no secure backend exists."""
    try:
        import keyring
        from keyring.backends.fail import Keyring as FailKeyring

        if isinstance(keyring.get_keyring(), FailKeyring):
            return False
        keyring.set_password("jarvis", name, value)
        return True
    except Exception:
        return False
