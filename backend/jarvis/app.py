"""The Jarvis application object: wires services together and owns the conversation loop."""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from . import agents as agents_mod
from . import byok
from .care import Care
from . import automation as automation_mod
from .agents import AgentRuntime
from .automation import AutomationEngine, Monitor, Proactive
from .config import Settings, get_secret, load_settings
from .db import Database, new_id
from .events import EventBus
from .listen import VoiceService
from .knowledge import HashingEmbedder, KnowledgeBase, Memory, QueryEmbeddingCache, make_embedder
from .shared_memory import SharedMemory
from .agent_gateway import AgentGateway
from .agent_activity import AgentActivity
from .llm.base import FORCE_PROVIDER, PLAN, LLMProvider, LLMRouter
from .llm import offline as offline_mod
from .llm.offline import Env, OfflineProvider, fast_talk, match_rules, with_context
from .security import AuditLog, PathGuard, looks_secret
from .connector import ConnectorHub
from .capabilities import CapabilityManager
from . import uia
from .tools import browser, capability, coding, desktop, everyday, files, images, personal, projects, research, system, tab, whatsapp
from .tools.registry import ToolExecutor, ToolRegistry, ToolResult, UNVERIFIED_VOICE
from .translate import NLLB, Translator, language_of
from .voice import build_voice
from .workspace import WorkspaceWatcher
from .perception import PerceptionEngine, PerceptionSampler

AFFIRM_ALL = re.compile(r"^\s*(hey\s+)?((?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))[,\s]+)?(approve all|yes to all|approve (them|these|everything)( all)?|approve for (this|the) (whole )?task|always allow( this)?( for (this|the) task)?)[\s.!]*$", re.I)
MAX_CONTINUATIONS = 20
AFFIRM = re.compile(r"^\s*(hey\s+)?(((?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))|ஜார்விஸ்)[,\s]+)?(yes|yep|approve[d]?|go ahead|do it|confirm(ed)?|proceed|yes,? (do it|please|go ahead)"
                    r"|சரி|ஆமா|ஆமாம்|சரி,?\s*(செய்|பண்ணு)\S*|செய்|பண்ணு|அனுமதிக்கிறேன்)[\s.!]*$", re.I)  # Tamil: OK / yes / do it
DENY = re.compile(r"^\s*(hey\s+)?(((?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))|ஜார்விஸ்)[,\s]+)?(no|nope|deny|denied|cancel( it| that)?|don'?t|stop|abort"
                  r"|வேண்டாம்|வேணாம்|இல்லை|இல்ல|ரத்து\s*(செய்|பண்ணு)?\S*)[\s.!]*$", re.I)  # Tamil: don't / no / cancel (written and spoken)
# "stop" and nothing else: halts what JARVIS is doing
STOP = re.compile(r"^\W*(?:(?:hey\s+)?(?:(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))|ஜார்விஸ்)\W+)?(?:stop(?:\s+(?:it|that|now|everything))?|cancel|abort|நிறுத்து\S*)(?:\W+(?:(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))|ஜார்விஸ்))?\W*$", re.I)
# "learn my voice" / "train my voice" / "teach you my voice" / என் குரலைக் கத்துக்கோ: record the owner's "Jarvis" for their wake model
# "set up the browser connector" / "connect my browser" / "install the extension": open what the owner needs to install it
SETUP_CONNECTOR = re.compile(r"\b(?:set\s*up|install|connect|add|enable|pair)\s+(?:the\s+|my\s+|your\s+)?(?:(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))\s+)?"
                             r"(?:browser(?:\s+(?:connector|extension))?|connector|extension)\b"
                             r"|(?:பிரவுசர|ப்ரவுசர|browser)\S*\s*.{0,12}?(?:கனெக்ட்|இணை|connect)", re.I)
# "Now do you have my browser settings access?" - the model said no while Chrome was connected (2026-11-22), so questions
# about reaching the browser are answered from the connector's real state
BROWSER_ACCESS = re.compile(r"^(?:\W*(?:now|so|ok(?:ay)?|hey|(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))|and|then)\b)*\W*(?:do|does|did|have|has|can|could|are|is|will)\b"
                            r"(?=.*\b(?:browser|chrome|edge|tabs?|connector|extension)\b)"
                            r"(?=.*\b(?:access|connected|connection|control|linked|paired|reach)\b)", re.I)
LEARN_VOICE = re.compile(r"\b(?:learn|train|teach\s+(?:you|(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))))\s+(?:on\s+)?my\s+voice\b|\brecogni[sz]e\s+my\s+voice\b|\bvoice\s+(?:training|enrol+ment)\b"
                         r"|(?:என்|என்னோட|என்னுடைய)\s*குரல\S*\s*(?:கத்து|கற்று|பழகு|தெரிஞ்சு)", re.I)
HISTORY_CHAR_BUDGET = 16_000
LOCAL_HISTORY_CHAR_BUDGET = 5_000  # local models usually run with a small context window


class Jarvis:
    def __init__(self, settings: Settings | None = None, providers: list[LLMProvider] | None = None):
        self.settings = settings or load_settings()
        offline_mod.TAMIL_STYLE = self.settings.tamil_style
        self._warned: dict[str, float] = {}  # provider -> when its failure was last shown
        self.model_warm: dict = {}  # last preload of the local model (see _keep_model_warm)
        self.translator = Translator(self.settings.translator_dir or self.settings.data_dir / "models" / "nllb-200-distilled-600M-ct2-int8")
        self.db = Database(self.settings.db_path)
        self.bus = EventBus()
        self.audit = AuditLog(self.db)
        self.guard = PathGuard(self.settings.allowed_roots, self.settings.data_dir, self.settings.blocked_paths)
        self.embedder = make_embedder(self.settings)  # neural embedder for personal/project memory and RAG
        self.tool_embedder = HashingEmbedder()  # low-latency intent ranking; tool names and curated aliases are lexical
        self.kb = KnowledgeBase(self.db, self.embedder)
        self.memory = Memory(self.db, self.embedder)
        self.shared_memory = SharedMemory(self.db, self.embedder)
        self.agent_gateway = AgentGateway(self.db, self.shared_memory)
        self.agent_activity = AgentActivity(self.settings.allowed_roots)
        self.http_transport = None  # injectable for tests
        self.mail_factory = None  # injectable for tests: (kind, config) -> IMAP/SMTP connection
        self.capture_screen = desktop.capture_screen  # injectable for tests
        self.ui_controls = uia.read_controls  # likewise
        self.perception = PerceptionEngine()
        self.perception_sampler = PerceptionSampler(
            self.perception,
            capture=self.capture_screen,
            active_window=lambda: desktop.active_window(None).get("title", ""),
            enabled=lambda: self.capabilities().get("screen_access", False),
        )
        self.browser = browser.BrowserSession(self)
        self.connector = ConnectorHub()  # the JARVIS Connector extension in the owner's own browser
        self._popup_fills: dict[str, float] = {}  # tab_fill approvals started by the extension popup's button -> when
        self.proactive = Proactive(self)
        self.care = Care(self)
        self.monitor = Monitor(self)
        self.automation = AutomationEngine(self)
        self.agents = AgentRuntime(self)
        self.tools = ToolRegistry()
        self.executor = ToolExecutor(self)
        self.capabilities_manager = CapabilityManager(self)
        system.register(self.tools)
        files.register(self.tools, self)
        coding.register(self.tools, self)
        research.register(self.tools)
        images.register(self.tools)
        desktop.register(self.tools, self)
        personal.register(self.tools, self)
        browser.register(self.tools, self)
        everyday.register(self.tools)
        tab.register(self.tools)
        whatsapp.register(self.tools)  # through the agent control plane's send-only gateway; every message asks
        projects.register(self.tools)
        automation_mod.register(self.tools, self)
        capability.register(self.tools)
        agents_mod.register(self.tools, self)
        self.offline = OfflineProvider(Env(home=self.settings.allowed_roots[0], default_project=lambda: self.db.get_setting("default_project", ""),
                                           workflows=self.automation.list))
        self.llm = LLMRouter(providers if providers is not None else self._build_providers(), on_event=self._llm_event, timeout=self.settings.llm_timeout)
        self.llm.on_result = lambda provider, seconds, error: byok.note(self, provider, seconds, error)
        self.stt, self.tts = build_voice(self.settings)
        self.voice = VoiceService(self)  # offline wake word + speech recognition; started by the desktop app
        # which projects have AI agents (Claude Code, Codex, Gemini CLI...) working on them; scanned in the background
        self.workspace = WorkspaceWatcher(roots=[str(r) for r in self.settings.allowed_roots], home=str(Path.home()),
                                          is_private=lambda p: self.guard.is_sensitive(Path(p)), extra=self._own_agents)
        self.selftest = None  # the running/last self-test (selftest.py)
        self._chat_tasks: dict[str, asyncio.Task] = {}
        self._background: set[asyncio.Task] = set()
        self._continuations: dict[str, int] = {}
        self._continuing: set[str] = set()  # conversations with an automatic continuation running
        self._voice_offer: tuple[str, str, float] | None = None  # approval read out: (id, conversation, when)
        self._decisions: dict[str, int] = {}  # per conversation: approval decisions so far (numbered)
        self._continued: dict[str, int] = {}  # per conversation: the decisions the latest continuation already covers
        for name in ("delete_path", "run_command", "git_commit"):  # always ask, every time
            self.tools.get(name).grantable = False
        for name in ("fetch_url", "web_search", "github_repo_info", "browser_open", "browser_read", "browser_click", "browser_fill", "screen_read", "clipboard_read", "weather", "research"):
            self.tools.get(name).untrusted_output = True
        for name in ("web_search", "fetch_url", "github_repo_info", "weather", "research"):  # arguments leave the computer
            self.tools.get(name).outbound = True
        for name in ("remember", "set_my_details"):  # trusted later: memories go into every request, details into forms
            self.tools.get(name).writes_memory = True

    # -- providers ---------------------------------------------------------------
    def _build_providers(self) -> list[LLMProvider]:
        from .llm.providers import AnthropicProvider, OpenAICompatProvider

        s, chain = self.settings, []
        want = s.llm_provider
        has_anthropic = bool(get_secret("ANTHROPIC_API_KEY") or get_secret("ANTHROPIC_AUTH_TOKEN"))
        if want == "anthropic" or (want == "auto" and has_anthropic):
            chain.append(AnthropicProvider(s.anthropic_model, s.anthropic_effort, get_secret("ANTHROPIC_API_KEY")))
        if s.openai_base_url and s.openai_model and want in ("auto", "openai_compat", "anthropic"):
            compat = OpenAICompatProvider(s.openai_base_url, s.openai_model, get_secret("OPENAI_API_KEY"), stream=s.openai_stream, keep_alive=s.openai_keep_alive, max_tokens=s.openai_max_tokens,
                                          reasoning=s.openai_reasoning)
            chain.insert(0, compat) if want == "openai_compat" else chain.append(compat)
        if want != "offline":  # keys saved in Settings: after the local model, unless the user prefers them first
            at = 0
            if byok.choice(self) != "cloud" and want != "anthropic":
                chain.sort(key=lambda p: p.name != "openai_compat")  # local first
                at = int(bool(chain) and chain[0].name == "openai_compat")
            chain[at:at] = byok.cloud_providers(self)
        chain.append(self.offline)  # always last: graceful degradation
        return chain

    async def switch_model(self) -> None:
        """Rebuild the model chain after the user changed provider."""
        old = self.llm.primary
        self.llm.providers = self._build_providers()
        self.llm.wake_all()
        if old.name == "openai_compat" and self.llm.primary.name == "cloud" and hasattr(old, "unload"):
            await old.unload()  # the local model's memory is not needed now
        self.audit.record(actor="user", tool="settings.provider", level="confirm", decision="user-action",
                          args={"chain": [f"{p.name}:{p.model}" for p in self.llm.providers]}, outcome="ok")

    def _llm_event(self, type_: str, **data) -> None:
        self.bus.emit(type_, **data)
        # one warning per provider per half hour: a local model that is off would otherwise warn every minute
        if not data.get("retrying") and not data.get("quiet") and time.monotonic() - self._warned.get(data["label"], -1e9) > 1800:
            self._warned[data["label"]] = time.monotonic()
            note = self.db.notify("warning", f"Language model '{data['label']}' failed", f"{data['error']}" + (f" Falling back to '{data['next_label']}'." if data.get("next") else ""))
            self.bus.emit("notification", notification=note)

    CAPABILITIES = {"screen_access": "Read and observe the screen (while enabled, Spideyy samples for changes every 5 seconds, briefly faster after changes; the background sampler does not retain screenshots or run OCR)",
                    "desktop_control": "Move the mouse and type (each action still asks for approval)",
                    "browser_control": "Drive Spideyy's own browser window (clicks and form input still ask for approval)"}

    def capabilities(self) -> dict:
        """High-impact abilities, all off by default. Only the user (Settings / API) can change them - no tool can."""
        stored = self.db.get_setting("capabilities", {})
        return {name: bool(stored.get(name, False)) for name in self.CAPABILITIES}

    def provider_info(self) -> dict:
        return {"chain": [{"name": p.name, "model": p.model} for p in self.llm.providers], "last_used": self.llm.last_used,
                "degraded": self.llm.primary.name == "offline", "recent_failures": self.llm.failures[-5:]}

    # -- lifecycle -----------------------------------------------------------------
    async def start(self) -> None:
        self.monitor.start()
        self.proactive.start()
        self.automation.start()
        self.perception_sampler.start()
        self._warm_task = asyncio.create_task(self._keep_model_warm(), name="jarvis-model-warm")
        if self.settings.listen_on_start:
            self.voice.start(asyncio.get_running_loop())
        self._timer_task = asyncio.create_task(self._timers_loop(), name="jarvis-timers")
        if self.settings.watch_agents:
            # also published for the agent control plane (D:\spideyy\agent-control-plane), which shows it as observed
            # context next to hook-confirmed work - see WorkspaceWatcher.observation
            self.workspace.publish_to = str(self.settings.data_dir / "observer" / "agents.json")
            self.workspace.start()

    def _own_agents(self) -> list[dict]:
        """JARVIS's own agents while a task runs, shown next to the other AIs (one row: "JARVIS")."""
        return [{"name": "Spideyy", "kind": f"Spideyy {a.get('agent', 'agent')}"} for a in list(self.agents.active.values())]

    async def _timers_loop(self) -> None:
        """Timers and alarms (tools/everyday.py) ring on time: checked twice a second (the reminder loop's 15 s
        would make a one-minute timer up to 15 s late). A missed one (JARVIS was not running) rings at start."""
        while True:
            try:
                items = everyday.timers(self)
                now = time.time()
                due = [t for t in items if t["due"] <= now]
                if due:
                    self.db.set_setting("timers", [t for t in items if t not in due])
                    self.bus.emit("timers.changed", timers=[t for t in items if t not in due])
                    for t in due:
                        self.proactive.announce("Timer" if t["kind"] == "timer" else "Alarm", everyday.due_message(t), t["kind"])
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a broken timer must not stop the others
                pass
            await asyncio.sleep(0.5)

    WARM_EVERY = 45 * 60  # seconds; shorter than the 2 h keep-alive, so the model stays loaded while JARVIS runs

    async def _keep_model_warm(self) -> None:
        """Load the local model at start-up with its fixed prompt already processed, and refresh that now and then, so a
        request after a quiet hour is as fast as one a minute later. Failures (Ollama not running, not enough memory)
        are reported once and retried quietly; requests still work, they are just slower."""
        reported = False
        while True:
            delay = self.WARM_EVERY
            try:
                if self.care.hold_model():  # given back because memory was full: don't take it again unasked
                    await asyncio.sleep(10 * 60)
                    continue
                t0 = time.time()
                usage = await agents_mod.warm_local_model(self)
                if usage is None:
                    return  # no local model to warm
                self.model_warm = {"at": time.time(), "seconds": round(time.time() - t0, 1), "prompt_tokens": usage.get("prompt_tokens"),
                                   "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens")}
                reported = False
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - warming is best effort
                self.model_warm = {"at": time.time(), "error": str(e)[:300]}
                if not reported:
                    note = self.db.notify("warning", "Local model could not be preloaded", f"{e}. The first reply may be slow.")
                    self.bus.emit("notification", notification=note)
                    reported = True
                delay = 10 * 60
            await asyncio.sleep(delay)

    async def stop(self) -> None:
        for name in ("_warm_task", "_timer_task"):
            task = getattr(self, name, None)
            if task:
                task.cancel()
        await asyncio.to_thread(self.voice.stop)
        self.workspace.stop()
        await self.perception_sampler.stop()
        primary = self.llm.local
        if getattr(primary, "keep_alive", "") and hasattr(primary, "unload"):
            await primary.unload()  # give the model's memory back when JARVIS quits
        await self.monitor.stop()
        await self.proactive.stop()
        await self.browser.close()
        await self.automation.stop()
        self.db.close()

    # -- conversations -------------------------------------------------------------
    def _add_message(self, conversation_id: str, role: str, content: str, meta: dict | None = None) -> dict:
        msg = {"id": new_id("msg_"), "conversation_id": conversation_id, "role": role, "content": content, "meta": meta or {}, "created": time.time()}
        self.db.insert("messages", msg)
        self.db.execute("INSERT INTO messages_fts(content, message_id, conversation_id) VALUES (?,?,?)", (content, msg["id"], conversation_id))
        self.db.update("conversations", conversation_id, updated=msg["created"])
        return msg

    def _history(self, conversation_id: str, exclude_id: str) -> tuple[list[dict], str]:
        """Short-term memory: the most recent turns verbatim within a budget; older turns as a summary."""
        rows = [r for r in self.db.query("SELECT * FROM messages WHERE conversation_id=? ORDER BY created", (conversation_id,)) if r["id"] != exclude_id]
        kept, used = [], 0
        for r in reversed(rows):
            used += len(r["content"])
            if used > (LOCAL_HISTORY_CHAR_BUDGET if self.llm.current().name == "openai_compat" else HISTORY_CHAR_BUDGET) and kept:
                break
            kept.append(r)
        kept.reverse()
        older = rows[: len(rows) - len(kept)]
        summary = ""
        if older:
            asks = [r["content"].strip().splitlines()[0][:140] for r in older if r["role"] == "user"]
            summary = "Earlier in this conversation the user asked about: " + " | ".join(asks[-12:])
        history: list[dict] = []
        for r in kept:
            role = "assistant" if r["role"] == "assistant" else "user"
            content = r["content"] if r["role"] != "event" else f"[system event] {r['content']}"
            if history and history[-1]["role"] == role:
                history[-1]["content"] += "\n\n" + content
            else:
                history.append({"role": role, "content": content})
        while history and history[0]["role"] != "user":
            history.pop(0)
        return history, summary

    async def chat(self, text: str, conversation_id: str | None = None, actor: str = "chat", source: str = "text",
                    resume_task_id: str | None = None) -> dict:
        text = text.strip()
        if not text:
            raise ValueError("Empty message")
        now = time.time()
        if conversation_id is None or not self.db.one("SELECT id FROM conversations WHERE id=?", (conversation_id,)):
            conversation_id = conversation_id or new_id("c_")
            self.db.insert("conversations", {"id": conversation_id, "title": text[:70], "summary": "", "created": now, "updated": now})
        # One answer at a time per conversation: a new message from the user replaces the answer still being worked out
        # (the new turn sees the earlier message in its history). "Create a tab opening google.com" then "in my account"
        # once ran side by side and gave two contradicting answers (2026-11-20).
        running = self._chat_tasks.get(conversation_id)
        if actor == "chat" and running and not running.done() and running is not asyncio.current_task():
            running.cancel()
            await asyncio.wait([running], timeout=10)
        if actor == "continuation":  # an internal nudge, not something the user said: keep it out of the transcript
            user_msg = {"id": "", "conversation_id": conversation_id, "role": "event", "content": "", "meta": {}, "created": now}
            self.bus.emit("chat.resume", conversation_id=conversation_id)
        else:
            user_msg = self._add_message(conversation_id, "user", text, {"source": source, "actor": actor})
            self.bus.emit("chat.start", conversation_id=conversation_id, message=user_msg)

        # Spoken/typed approval. Deliberately handled here, on the user's own words, and NOT exposed
        # as a tool - a model must never be able to approve its own pending action.
        if actor == "chat":
            self._continuations.pop(conversation_id, None)  # a real message from the user resets the auto-continue budget
        if actor == "chat" and AFFIRM_ALL.match(text):
            pending = self.db.query("SELECT * FROM approvals WHERE status='pending' AND conversation_id=? ORDER BY created", (conversation_id,))
            if pending:
                done, refused = [], []
                for ap in pending:
                    try:
                        done.append((await self.executor.decide(ap["id"], True, scope="task"))["tool"])
                    except Exception:
                        refused.append(ap["tool"])
                reply = (f"Approved {len(done)} action(s). I won't ask again for {', '.join(sorted(set(done)))} during this task (30 minutes)." if done else "") + \
                        (f" {', '.join(sorted(set(refused)))} must be approved one at a time - still waiting on that." if refused else "")
                return self._finish(conversation_id, reply.strip(), {"provider": "policy"})
        if actor == "chat" and BROWSER_ACCESS.search(text):
            return self._finish(conversation_id, self.browser_access(), {"provider": "policy", "connector_status": True})
        if actor == "chat" and SETUP_CONNECTOR.search(text):
            return self._finish(conversation_id, self.setup_connector(), {"provider": "policy", "connector_setup": True})
        if actor == "chat" and LEARN_VOICE.search(text) and UNVERIFIED_VOICE.get():
            # someone else must not be able to add their voice to the owner's
            return self._finish(conversation_id, "I couldn't confirm that was you. Use Settings, then Learn my voice.", {"provider": "policy"})
        if actor == "chat" and LEARN_VOICE.search(text):
            # "learn my voice": only the user's own words start a recording session (never a tool or a web page)
            lang = "ta" if re.search(r"[஀-௿]", text) else "en"
            return self._finish(conversation_id, self.voice.enroll(lang), {"provider": "policy", "enroll": True})
        if actor == "chat" and (answered := await self._voice_approval(text, conversation_id, source)):
            return answered
        if actor == "chat" and (AFFIRM.match(text) or DENY.match(text) or STOP.match(text)):
            pending = self.db.query("SELECT * FROM approvals WHERE status='pending' AND conversation_id=? ORDER BY created", (conversation_id,))
            if len(pending) == 1 and source == "voice" and AFFIRM.match(text) and time.time() - pending[0]["created"] > 600:
                return self._finish(conversation_id, "That request is over ten minutes old. Please approve it on screen.", {"provider": "policy"})
            if len(pending) == 1:
                ap = await self.executor.decide(pending[0]["id"], bool(AFFIRM.match(text)))
                reply = {"executed": "Approved and done.", "failed": f"Approved, but it failed: {ap['result']}", "denied": "Understood - cancelled. Nothing was changed."}[ap["status"]]
                return self._finish(conversation_id, reply, {"approval": ap["id"], "provider": "policy"})
            if len(pending) > 1:
                return self._finish(conversation_id, f"There are {len(pending)} actions waiting. Please approve or deny each one on screen so I act on the right one.", {"provider": "policy"})

        if actor == "chat":
            self.care.last_chat, self.care.unloaded = now, False
            if (said := await self.care.answer(text, user_msg["id"])) is not None:
                return self._finish(conversation_id, said, {"provider": "policy", "care": True})

        if actor == "chat" and self._NAME_QUESTION.match(text):
            return self._finish(conversation_id, self._known_name_answer(), {"provider": "memory", "memory_lookup": True})

        use_fast_path = actor == "chat" and self.fast_path_applies(text)
        # which AI takes this request; kept for the whole turn, so the agent mode cannot change halfway
        PLAN.set(None if use_fast_path else await byok.plan(self, byok.is_big(text)))
        # Only exact deterministic small talk is context-free. Keep the full
        # memory path for tool requests, contextual questions and disabled fast mode.
        context_free = (actor == "chat" and (use_fast_path or self.llm.primary.name == "offline")
                        and fast_talk(text) is not None
                        and match_rules(text, self.offline.env) is None)
        history, summary = self._history(conversation_id, user_msg["id"])
        notes = []
        if summary:
            notes.append(summary)
        query_cache = QueryEmbeddingCache()
        memories = [] if context_free else self.memory.recall(text, k=4, query_cache=query_cache)
        if memories:
            notes.append("Long-term memory relevant to this request:\n" + "\n".join(f"- {m['content']}" for m in memories))
        if actor == "chat" and not context_free and (past := self.care.past(text, conversation_id)):
            notes.append("What the user said in earlier chats (may be out of date):\n" + "\n".join(past))
        if source == "voice":  # every extra word is ~0.3 s of a local model on a busy laptop, and it is read aloud
            notes.append("This request was spoken and the reply is read aloud: answer in at most two short sentences.")
        default_project = "" if context_free else self.db.get_setting("default_project", "")
        # An explicit project mentioned in this turn takes precedence over the default project.
        # This lets one conversation reason across Sentinel, Forge AI, EDIT2, etc. without leaking
        # one project's scoped decisions into another project's request.
        project_scopes = [] if context_free else self.shared_memory.project_scopes(text, default_project=default_project, limit=3)
        project = (project_scopes[0] if project_scopes else "") or default_project
        if project:
            notes.append(f"Project context for this request: {project}.")
            activity = self.agent_activity.snapshot(project, limit=8)
            if activity["tasks"]:
                notes.append("Other AI sessions reported by the existing device hooks (status only, not verified task results):\n" + "\n".join(
                    f"- {row['app']} on {row['project']}: {row['status']} (last signal {row['updated_at']})"
                    for row in activity["tasks"] if row["status"] in {"active", "stale", "blocked", "waiting", "idle"}))
        shared, seen_shared = [], set()
        # Reuse the personal-memory query vector lazily across every visible shared scope.
        # Empty stores do not trigger inference, and vectors never persist across turns.
        for scope in project_scopes:
            for item in self.shared_memory.search(text, project=scope, agent=self.root_agent(), limit=3,
                                                  query_cache=query_cache):
                if item["id"] not in seen_shared:
                    shared.append(item)
                    seen_shared.add(item["id"])
            if len(shared) >= 6:
                break
        if shared:
            notes.append("Approved shared agent memory (source and scope preserved):\n" + "\n".join(
                f"- [{m['scope']}:{m.get('project') or 'global'} | {m['kind']} | {m['source_agent']} | confidence {m['confidence']:.2f}] {m['content']}"
                for m in shared))

        streamed: list[str] = []

        def on_text(piece: str) -> None:
            streamed.append(piece)
            self.bus.emit("chat.delta", conversation_id=conversation_id, text=piece)

        self.bus.set_state("thinking")
        self.bus.active_task = {"conversation_id": conversation_id, "title": text[:120], "started": now}
        self._chat_tasks[conversation_id] = asyncio.current_task()  # type: ignore[assignment]
        # Fast path: a slow local model should not be made to think about "turn the volume up".
        pin = FORCE_PROVIDER.set("offline") if use_fast_path else None
        via = self.translation_language(text) if pin is None and actor == "chat" else None
        try:
            if via:
                result, via_english = await self._run_via_english(text, via, conversation_id=conversation_id, history=history,
                                                                  context_note="\n\n".join(notes), actor=actor, on_text=on_text)
            else:
                via_english = None
                started = self.db.one("SELECT agent FROM tasks WHERE id=?", (resume_task_id,)) if resume_task_id else None  # a task goes on as it began
                result = await self.agents.run(started["agent"] if started else self.root_agent(pinned_offline=pin is not None), text, conversation_id=conversation_id, history=history,
                                               context_note="\n\n".join(notes), actor=actor, on_text=on_text,
                                               resume_task_id=resume_task_id)
        except asyncio.CancelledError:
            partial = "".join(streamed).strip()
            self._finish(conversation_id, (partial + "\n\n" if partial else "") + "_(interrupted)_", {"interrupted": True}, state="idle")
            raise
        finally:
            if pin is not None:
                FORCE_PROVIDER.reset(pin)
            if self._chat_tasks.get(conversation_id) is asyncio.current_task():  # an interrupted turn ending late must not
                self._chat_tasks.pop(conversation_id, None)                      # forget the newer turn (it could not be cancelled)
            self.bus.active_task = None
        meta = {"task_id": result.task_id, "provider": result.provider, "tools": result.tools_used, "pending_approvals": result.pending_approvals,
                "errors": result.errors, "agents": sorted({t["agent"] for t in result.tools_used} | {"orchestrator"})}
        if via_english:
            meta["via_english"] = via_english
        failed = bool(result.errors) and not result.tools_used
        if actor == "chat":
            learned = self.auto_memory(text, conversation_id=conversation_id)
            if learned:
                meta["learned"] = learned
        reply = result.text
        if meta.get("learned"):
            reply += "\n\nNoted. Say “forget that” to remove it."
        return self._finish(conversation_id, reply, meta, state="error" if failed else "idle")

    def _finish(self, conversation_id: str, text: str, meta: dict, state: str = "idle") -> dict:
        msg = self._add_message(conversation_id, "assistant", text, meta)
        self.bus.emit("chat.done", conversation_id=conversation_id, message=msg)
        self.bus.set_state(state)
        return {"conversation_id": conversation_id, "message_id": msg["id"], "text": text, **meta}

    async def _voice_approval(self, text: str, conversation_id: str, source: str) -> dict | None:
        """A spoken "yes" to something asked elsewhere or long ago: read it out, and only a second "yes" approves it."""
        offer, self._voice_offer = self._voice_offer, None  # any other message withdraws it
        if source != "voice":
            return None
        yes = bool(AFFIRM.match(text))
        if offer and offer[1] == conversation_id and time.time() - offer[2] < 60 and (yes or DENY.match(text)):
            if self.db.one("SELECT 1 FROM approvals WHERE id=? AND status='pending'", (offer[0],)):
                ap = await self.executor.decide(offer[0], yes)
                reply = {"executed": "Approved and done.", "failed": f"Approved, but it failed: {ap['result']}", "denied": "Understood - cancelled. Nothing was changed."}[ap["status"]]
                return self._finish(conversation_id, reply, {"approval": ap["id"], "provider": "policy"})
        pending = self.db.query("SELECT * FROM approvals WHERE status='pending'") if yes else []
        if len(pending) != 1:
            return None
        ap = pending[0]
        if ap["conversation_id"] == conversation_id:
            if time.time() - ap["created"] <= 600:
                return None  # just asked here: one "yes" is enough
        else:
            last = self.db.one("SELECT content FROM messages WHERE conversation_id=? AND role='assistant' ORDER BY created DESC LIMIT 1", (conversation_id,))
            if last and last["content"].rstrip().endswith("?"):
                return None  # the "yes" answers that question
        read = self._read_out(ap)
        if not read:
            return self._finish(conversation_id, "Something is waiting for your approval, but I can't safely read it out. Please check it on screen.", {"provider": "policy"})
        self._voice_offer = (ap["id"], conversation_id, time.time())
        return self._finish(conversation_id, f"This is waiting: {read}. Say yes again to approve it, or no to cancel.", {"provider": "policy"})

    @staticmethod
    def _read_out(ap: dict) -> str:
        """The whole preview as it can be heard; "" when hearing it would not be seeing it (flagged, long, hidden parts)."""
        preview = " ".join(ap["preview"].split())
        hidden = "```" in preview or "](" in preview or "file:" in preview or re.search(r"https?://\S*[?#]", preview)
        if ap["origin"].get("held_back") or hidden or len(preview) > 300:
            return ""
        return re.sub(r"https?://", "", preview).rstrip(".")  # a bare address is spoken; "http://..." becomes "link"

    _NAME_QUESTION = re.compile(r"^\s*(?:(?:hey\s+)?(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))[, ]+)?(?:what(?:'s| is)\s+my\s+name|do you know my name|do you remember my name)\s*[?.!]*$", re.I)
    _NAME_FACT = re.compile(r"\bmy name is\s+([A-Za-z][A-Za-z'’-]*(?:\s+[A-Za-z][A-Za-z'’-]*){0,3})", re.I)

    def _known_name_answer(self) -> str:
        """Answer identity lookups from local records; never spend a slow LLM call on a deterministic fact."""
        candidates: list[tuple[float, str, str]] = []
        for row in self.db.query("SELECT content, created FROM messages WHERE role='user' ORDER BY created DESC LIMIT 300"):
            candidates.append((float(row["created"] or 0), str(row["content"] or ""), "conversation"))
        for row in self.db.query("SELECT content, created, status FROM memory_proposals ORDER BY created DESC LIMIT 200"):
            candidates.append((float(row["created"] or 0), str(row["content"] or ""), str(row["status"] or "pending")))
        for row in self.db.query("SELECT content, created FROM memories ORDER BY created DESC LIMIT 200"):
            candidates.append((float(row["created"] or 0), str(row["content"] or ""), "approved"))
        for _, content, status in sorted(candidates, key=lambda item: item[0], reverse=True):
            match = self._NAME_FACT.search(content)
            if match:
                name = match.group(1).strip(" .,!?:;")
                if status == "pending":
                    return f"You told me your name is {name}. I have it queued for your approval as a long-term memory."
                return f"Your name is {name}."
        return "You haven't told me your name yet."

    _FACT_PATTERNS = [re.compile(p, re.I) for p in (
        r"\bmy name is\s+[A-Z][\w\-]+", r"\bcall me\s+\w+", r"\bI(?:'m| am) (?:a|an)\s+\w+", r"\bI (?:work|am working) (?:at|on|for|as|in)\s+\w+",
        r"\bI (?:really |usually |always |never |mostly )?(?:prefer|like|love|hate|dislike|use|avoid|want you to)\s+\w+", r"\bI (?:always|never|usually)\s+\w+",
        r"\bmy (?:\w+ ){0,2}(?:is|are)\s+\w+", r"\bI live in\s+\w+", r"\bdon'?t (?:ever )?(?:call|use|send|show)\b")]

    POPUP_FILL_SECONDS = 600

    POPUP_ASKS = {"fill": "fill this form", "answer": "answer the questions on this page", "summary": "summarise this page"}

    async def popup_fill(self, action: str = "fill") -> dict:
        """The extension popup's buttons ("Fill this form", "Answer the questions", "Summarise this page"): the same as saying
        it (nothing is filled yet). Returns JARVIS's reply and the id of a pending fill, which only that popup may approve."""
        if action not in self.POPUP_ASKS:
            raise ValueError("unknown request")
        r = await self.chat(self.POPUP_ASKS[action], source="extension")
        approval = None
        for aid in r.get("pending_approvals") or []:
            ap = self.db.one("SELECT tool, status FROM approvals WHERE id=?", (aid,))
            if ap and ap["tool"] == "tab_fill" and ap["status"] == "pending":
                approval = aid
        if approval:
            self._popup_fills[approval] = time.time()
        return {"text": r["text"], "approval": approval}

    async def popup_decide(self, approval: str, approve: bool) -> dict:
        """"Fill" / "Cancel" in the popup - the user's own click in their browser. Only a tab_fill that the popup's button
        started in the last 10 minutes can be decided this way; everything else is approved in JARVIS as usual."""
        from .security import SecurityError

        started = self._popup_fills.pop(str(approval), None)
        ap = self.db.one("SELECT tool, status FROM approvals WHERE id=?", (str(approval),))
        if started is None or time.time() - started > self.POPUP_FILL_SECONDS or not ap or ap["tool"] != "tab_fill":
            raise SecurityError("that fill wasn't started from this button - approve it in Spideyy")
        ap = await self.executor.decide(str(approval), bool(approve), by="user")
        if not approve:
            return {"text": "OK, I left the form as it is.", "filled": 0}
        if ap["status"] != "executed":
            return {"text": f"I couldn't fill the form: {str(ap.get('result') or '')[:200]}", "filled": 0}
        import json

        try:
            data = json.loads(ap.get("result") or "{}")
        except ValueError:
            data = {}
        n, skipped = len(data.get("filled") or []), len(data.get("skipped") or [])
        text = f"Filled {n} field{'s' if n != 1 else ''}." + (f" {skipped} could not be filled." if skipped else "")
        return {"text": text + " Check them, then press Submit yourself.", "filled": n}

    def browser_access(self) -> str:
        """The honest answer to "do you have access to my browser?"."""
        if not self.connector.connected():
            return ("Not yet - your browser isn't connected to me. Say \"set up the browser connector\" and I'll open what's "
                    "needed.")
        ua = self.connector.info.get("browser", "")
        name = "Edge" if "Edg/" in ua else "Chrome" if "Chrome/" in ua else "browser"
        return (f"Yes - I'm connected to your {name}. I can read the tab you're on and fill forms with your details; every fill "
                "asks you first, and I never press Submit or fill passwords, OTPs, card or ID numbers. I can't change your "
                "browser's settings. Open a form and say \"fill this form\".")

    def setup_connector(self) -> str:
        """Open the default browser's extensions page and the extension folder (path on the clipboard), and say the rest."""
        from .connector import open_setup

        if self.connector.connected():
            return "Your browser is already connected to me. Open a form and say \"fill this form\"."
        try:
            info = open_setup()
        except Exception as e:  # noqa: BLE001
            return f"I couldn't open the setup pages ({type(e).__name__}). The extension is in {Path(__file__).resolve().parents[2] / 'extension'}."
        name = "Edge" if info["browser"] == "edge" else "Chrome"
        where = ("put the extension folder's path on your clipboard. In {n}: turn on Developer mode, click Load unpacked, paste the "
                 "path and choose Select folder." if info.get("copied", True) else
                 "the extension folder is highlighted there. In {n}: turn on Developer mode, click Load unpacked and choose that "
                 f"folder ({info['folder']}).").format(n=name)
        return (f"I've opened {name}'s extensions page and the Spideyy folder, and {where} "
                "Then approve the request on my icon - after that, say \"fill this form\" on any form.")

    def auto_memory(self, text: str, conversation_id: str = "") -> list[str]:
        """Save lasting facts the user states about themselves (the owner asked for this, 2026-12-24); "forget that" removes
        the last ones. A voice that could not be confirmed only queues them for review."""
        if not self.db.get_setting("auto_memory", True):
            return []
        saved, ids = [], []
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
            s = sentence.strip()
            if not (12 <= len(s) <= 220) or s.endswith("?") or re.match(r"^(hey\s+)?((?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))[,\s]+)?(remember|remind|find|open|search|show|what|how|why|can|could|please|create|make|delete|run)\b", s, re.I):
                continue
            if not any(p.search(s) for p in self._FACT_PATTERNS) or re.search(r"\bmy (computer|screen|clipboard|downloads?|documents?|desktop|project|repo|code|files?|folder|inbox|email|calendar)\b", s, re.I):
                continue
            if looks_secret(s) or tab.SENSITIVE.search(s):
                continue  # credentials and sensitive identifiers are never learned or proposed
            s = re.sub(r"^(by the way|btw|also|oh|and|fyi|just so you know)[,:\s]+", "", s, flags=re.I)
            existing = self.memory.recall(s, k=1, min_sim=0.6)
            if existing:
                continue
            content = f"The user said: \"{s.rstrip('.!')}\""
            if UNVERIFIED_VOICE.get():
                self.memory.propose(content, "fact", source_conversation_id=conversation_id, confidence=0.65,
                                    evidence={"source": "automatic_statement_detection", "original_text": s})
                continue
            ids.append(self.memory.remember(content, "fact")["id"])
            saved.append(s)
        if ids:
            self.care.noted_now(ids)
        return saved

    # Requests the rule engine recognises but a model answers better (they need synthesis, not a lookup).
    NOT_FAST = {"search_files", "kb_search", "web_search", "fetch_url", "repo_overview", "conversation_search", "create_plan", "recall", "kb_ingest", "shared_memory_search", "shared_memory_propose"}

    def root_agent(self, pinned_offline: bool = False) -> str:
        """team: orchestrator + specialists (least privilege, 4+ model calls per action).
        flat: one agent with a shortlist drawn from every tool (2 model calls per action). 'auto' picks flat for
        local OpenAI-compatible models, where each call is slow, and for everyday requests to a hosted one (half the calls, so
        a free daily limit lasts twice as long); team otherwise. The rule engine always uses team."""
        if pinned_offline or self.llm.current().name == "offline":
            return "orchestrator"
        mode = self.settings.agent_mode
        if mode == "auto":
            name, turn = self.llm.current().name, PLAN.get()
            mode = "flat" if name == "openai_compat" or (name == "cloud" and turn and not turn[1]) else "team"
        return "assistant" if mode == "flat" else "orchestrator"

    def translation_language(self, text: str) -> str | None:
        """The language to route through English for this request, or None. Only for a local model (hosted models
        write Tamil well), only when the translation model is installed, and only for a request in an Indian script."""
        if not self.settings.translate_via_english or self.llm.current().name != "openai_compat":
            return None
        lang = language_of(text)
        return lang if lang in NLLB and self.translator.available() else None

    TO_ENGLISH = "Translate the user's request below into English. Reply with only the English translation, nothing else.\n\n"

    async def _read_in_english(self, text: str, lang: str) -> tuple[str, str]:
        """(English version of the request, problem). Asks the chat model first, with the flat agent's fixed prompt and
        tools so the cached prefix is reused (~5-8 s); falls back to the translation model (~1 s)."""
        provider = self.llm.current()
        try:
            tools = [t for t in self.tools.all() if t.name not in agents_mod.FANOUT]
            resp = await provider.complete(agents_mod.flat_system(self), [{"role": "user", "content": with_context(self.TO_ENGLISH + text)}],
                                           [agents_mod.lean_spec(t) for t in agents_mod.flat_core(tools)], None, {"agent": "translate"})
            english = resp.text.strip().strip('"“”').strip()
            if english and not resp.tool_calls and language_of(english) is None:
                return english, ""
        except Exception:  # noqa: BLE001 - fall back to the translation model below
            pass
        try:
            english = (await asyncio.to_thread(self.translator.translate, text, lang, "en")).strip()
            return english, "" if english else "empty translation"
        except Exception as e:  # noqa: BLE001 - without a translation the model gets the original words
            return "", f"translation to English failed: {e}"

    async def _run_via_english(self, text: str, lang: str, *, conversation_id, history, context_note, actor, on_text):
        """Translate the request to English, let the model answer (and use tools) in English, translate the answer
        back. The English answer is not streamed: only the translated reply is shown and spoken.
        Measured on the owner's laptop: the chat model (Qwen3 4B) reads Tamil requests correctly (10/10) but writes poor
        Tamil; the translation model writes good Tamil but misread 2 of 8 requests. So the chat model reads, the
        translation model writes."""
        english, problem = await self._read_in_english(text, lang)
        if not english:
            result = await self.agents.run(self.root_agent(), text, conversation_id=conversation_id, history=history,
                                           context_note=context_note, actor=actor, on_text=on_text)
            return result, {"language": lang, "error": problem}
        result = await self.agents.run(self.root_agent(), english, conversation_id=conversation_id, history=history,
                                       context_note=context_note, actor=actor, on_text=None)
        english_reply = result.text
        try:
            reply = await asyncio.to_thread(self.translator.translate, english_reply, "en", lang)
            if lang == "ta":
                reply = offline_mod.tamil_styled(reply)  # the translation model writes formal Tamil; people speak it
        except Exception as e:  # noqa: BLE001 - better an English answer than none
            reply, english_reply = english_reply, english_reply + f"\n\n[translation back failed: {e}]"
        result.text = reply
        if reply:
            on_text(reply)
        return result, {"language": lang, "request": english, "reply": english_reply}

    def fast_path_applies(self, text: str) -> bool:
        """True when a model is configured but this request is a simple command the rule engine can do instantly."""
        if self.llm.primary.name == "offline" or not self.db.get_setting("fast_path", True) or len(text.split()) > 14:
            return False
        hit = match_rules(text, self.offline.env)
        if hit:
            return hit[1][0] not in self.NOT_FAST
        return fast_talk(text) is not None  # the time, the date, hello, thanks: no reason to wait for a model

    def cancel(self, conversation_id: str) -> bool:
        """Barge-in: the user interrupted. Stops the turn at its next await point."""
        task = self._chat_tasks.get(conversation_id)
        if task and not task.done():
            task.cancel()
            return True
        return False

    async def on_approval_decided(self, approval: dict, result: ToolResult) -> None:
        if approval.get("conversation_id") and self.db.one("SELECT id FROM conversations WHERE id=?", (approval["conversation_id"],)):
            verb = {"executed": "was approved and executed", "failed": "was approved but failed", "denied": "was denied by the user and not executed"}.get(approval["status"], approval["status"])
            msg = self._add_message(approval["conversation_id"], "event", f"Action `{approval['tool']}` {verb}. {approval['preview'].splitlines()[0]} Result: {result.to_model(600)}",
                                    {"approval": approval["id"], "status": approval["status"]})
            self.bus.emit("chat.event", conversation_id=approval["conversation_id"], message=msg)
        await self.automation.on_approval(approval, result)
        conv = approval.get("conversation_id")
        if conv and self.db.get_setting("auto_continue", True):
            seq = self._decisions[conv] = self._decisions.get(conv, 0) + 1
            task = asyncio.create_task(self._continue_after_approval(conv, seq))
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    async def _continue_after_approval(self, conversation_id: str, seq: int = 0) -> None:
        """Pick the task back up once its approvals are decided, so a multi-step job does not die at the
        first confirmation. Only for real models - the rule engine's requests are single-step."""
        await asyncio.sleep(0.05)
        running = self._chat_tasks.get(conversation_id)
        if running and not running.done():
            await asyncio.wait([running])
        if self.db.one("SELECT id FROM approvals WHERE status='pending' AND conversation_id=?", (conversation_id,)):
            return  # wait until every outstanding request is decided, then continue once
        # Several decisions made together (two clicks, "approve all") each schedule this; only one may continue, or the
        # model runs twice and repeats actions (found by the self-test, 2026-11-19): skip when a continuation is running,
        # or one started after this decision was made. No await between these checks and the bookkeeping below.
        if conversation_id in self._continuing or self._continued.get(conversation_id, 0) >= seq > 0:
            return
        self._continuing.add(conversation_id)
        self._continued[conversation_id] = self._decisions.get(conversation_id, 0)
        try:
            await self._continue_once(conversation_id)
        finally:
            self._continuing.discard(conversation_id)

    async def _continue_once(self, conversation_id: str) -> None:
        last = self.db.one("SELECT meta FROM messages WHERE conversation_id=? AND role='assistant' AND json_extract(meta,'$.task_id') IS NOT NULL ORDER BY created DESC LIMIT 1", (conversation_id,))
        if not last or last["meta"].get("provider") in (None, "offline", "policy"):
            return
        n = self._continuations.get(conversation_id, 0)
        if n >= MAX_CONTINUATIONS:
            self._finish(conversation_id, "I've paused here: this task has needed a lot of approvals in a row. Tell me to continue if you want me to keep going.", {"provider": "policy"})
            return
        self._continuations[conversation_id] = n + 1
        try:
            task_id = last["meta"].get("task_id")
            if not task_id or not self.db.one("SELECT id FROM tasks WHERE id=? AND conversation_id=?", (task_id, conversation_id)):
                return  # never resume into a new task if the original task cannot be identified
            await self.chat("The approval decision(s) above are in. Continue the original task from where you stopped: use the results, do not repeat "
                            "actions that already ran, do not retry anything that was denied, and give the final answer when the task is complete.",
                            conversation_id, actor="continuation", source="event", resume_task_id=task_id)
        except Exception as e:
            self.db.notify("error", "Could not continue the task", str(e))

    async def idle(self) -> None:
        """Wait for background continuations to finish (used by tests and graceful shutdown)."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)
