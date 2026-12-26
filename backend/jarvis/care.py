"""Looking after the owner unasked: memory running out, what JARVIS remembers, and one follow-up on a reminder.

Everything here that changes something (closing an app, forgetting, ticking off a task) happens in `answer`, which
the app calls with the user's own words only. No tool exposes it to a model or a web page."""
from __future__ import annotations

import asyncio
import ctypes
import os
import re
import sys
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import psutil

from .knowledge import search_conversations
from .tools.registry import UNVERIFIED_VOICE

if TYPE_CHECKING:
    from .app import Jarvis

LOW_PERCENT = 93.0      # "memory is full": about 1 GB left on a 16 GB laptop
ASK_EVERY = 30 * 60     # never nag
OFFER_FOR = 120         # seconds a bare "yes"/"no" still answers the question
IDLE_UNLOAD = 10 * 60   # the model is only given back when nobody has spoken for this long
RELOAD_NEEDS = 4.5e9    # free bytes before a model given back is loaded ahead of need again
NAMES = {"chrome": "Chrome", "msedge": "Edge", "code": "VS Code", "winword": "Word", "excel": "Excel", "powerpnt": "PowerPoint",
         "whatsapp": "WhatsApp", "chatgpt": "ChatGPT", "windowsterminal": "Terminal"}
NEVER_CLOSE = {"explorer", "python", "pythonw", "applicationframehost", "textinputhost", "systemsettings", "shellexperiencehost", "searchhost"}

_LEAD = r"^\W*(?:(?:hey\s+)?(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))\W+)?(?:(?:yes|ok(?:ay)?)\W+)?(?:please\s+)?"
CLOSE = re.compile(_LEAD + r"(?:close|quit|shut\s*down)\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:app|application))?(?:\s+please)?\W*$", re.I)
WHAT_CLOSE = re.compile(_LEAD + r"what\s+(?:can|should)\s+(?:i|we|you)\s+close\b", re.I)
STOP_ASKING = re.compile(_LEAD + r"(?:stop asking|don'?t ask)(?:\s+me)?(?:\s+about\s+(?:the\s+)?(?:memory|ram|that))?\W*$", re.I)
ASK_AGAIN = re.compile(_LEAD + r"(?:start asking|ask)(?:\s+me)?\s+about\s+(?:the\s+)?(?:memory|ram)(?:\s+again)?\W*$", re.I)
NOT_NOW = re.compile(_LEAD + r"(?:no(?:pe)?|not now|later|leave it|none|cancel)(?:\s+thanks)?\W*$", re.I)
YES = re.compile(_LEAD + r"(?:yes|yeah|yep|ok(?:ay)?|sure|done|i did(?: it)?|yes,? done)\W*$", re.I)
HOUR = re.compile(_LEAD + r"(?:remind me (?:again )?(?:in an hour|later))\W*$", re.I)
FORGET = re.compile(_LEAD + r"(?:forget that|don'?t remember that)\W*$", re.I)
ABOUT_ME = re.compile(_LEAD + r"what (?:do|did) you (?:know|remember) about me\b", re.I)
SAID = re.compile(_LEAD + r"what did i (?:say|ask|tell you)(?:\s+about\s+(.+?))?(?:\s+(today|yesterday))?\W*$", re.I)


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _windows() -> list[tuple[int, int]]:
    """(window, process id) of every app window the user can see."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    user32, dwm, found = ctypes.windll.user32, ctypes.windll.dwmapi, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        cloaked, pid = wintypes.DWORD(), wintypes.DWORD()
        dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
        if user32.IsWindowVisible(hwnd) and not cloaked.value and not user32.GetWindow(hwnd, 4) and user32.GetWindowTextLengthW(hwnd):
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            found.append((hwnd, pid.value))
        return True

    user32.EnumWindows(each, 0)
    return found


def open_apps() -> list[dict]:
    """Apps with a window, biggest first: {name, key, gb, windows}. JARVIS itself and the desktop are left out."""
    apps: dict[str, dict] = {}
    for hwnd, pid in _windows():
        try:
            p = psutil.Process(pid)
            stem = p.name().rsplit(".", 1)[0]
            if _key(stem) in NEVER_CLOSE or pid == os.getpid() or (stem.lower() == "msedge" and any(".jarvis" in a for a in p.cmdline())):
                continue
        except psutil.Error:
            continue
        app = apps.setdefault(stem.lower(), {"name": NAMES.get(_key(stem), stem), "key": _key(stem), "gb": 0.0, "windows": []})
        app["windows"].append(hwnd)
    for p in psutil.process_iter(["name", "memory_info"]):
        app = apps.get((p.info["name"] or "").rsplit(".", 1)[0].lower())
        if app and p.info["memory_info"]:
            app["gb"] += p.info["memory_info"].rss / 1e9
    return sorted(apps.values(), key=lambda a: -a["gb"])


def close_windows(windows: list[int]) -> None:
    """The polite way, as if the X was clicked: the app can still ask about unsaved work."""
    for hwnd in windows:
        ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE


def busy_screen() -> bool:
    """Full-screen app, game or presentation: not the moment to start talking."""
    if sys.platform != "win32":
        return False
    state = ctypes.c_int()
    ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    return state.value in (2, 3, 4)


class Care:
    def __init__(self, app: "Jarvis"):
        self.app = app
        self.offer: dict | None = None
        self.noted: list[str] = []
        self.noted_at = 0.0
        self.last_chat = 0.0
        self.unloaded = False
        self._strikes = 0
        self._asked = 0.0

    # -- asking -------------------------------------------------------------------------------------------------------
    def current(self) -> dict | None:
        if self.offer and time.time() > self.offer["until"]:
            self.clear()
        return self.offer

    def ask(self, kind: str, question: str, choices: list[str], data=None) -> None:
        self.offer = {"kind": kind, "question": question, "choices": choices, "until": time.time() + OFFER_FOR, "data": data}
        self.app.proactive.announce("Spideyy asks", question, "question")
        self.app.voice.listen_for_answer()
        self.app.bus.emit("assistant.offer", question=question, choices=choices)

    def clear(self) -> None:
        self.offer = None
        self.app.bus.emit("assistant.offer", question="", choices=[])

    async def tick(self) -> None:
        """Every reminder tick, in the desktop app only."""
        self.current()
        quiet = busy_screen()
        if psutil.virtual_memory().percent >= LOW_PERCENT:
            self._strikes += 1
            if self._strikes >= 2:  # sustained, not a spike
                await self._low_memory(quiet)
        else:
            self._strikes = 0
        if not quiet and not self.offer and self.app.bus.assistant_state == "idle":
            self._morning()
            self._follow_up()

    async def _low_memory(self, quiet: bool) -> None:
        model = self.app.llm.primary
        idle = self.app.bus.assistant_state == "idle" and time.time() - self.last_chat > IDLE_UNLOAD
        if idle and not self.unloaded and getattr(model, "keep_alive", "") and hasattr(model, "unload"):
            await model.unload()  # JARVIS's own share first; the next request loads it again (~50 s)
            self.unloaded, self._strikes = True, 0
            return
        if quiet or self.offer or time.time() - self._asked < ASK_EVERY or not self.app.db.get_setting("care_ask", True):
            return
        top = [a for a in await asyncio.to_thread(open_apps) if a["gb"] >= 0.4][:2]
        if top:
            self._asked = time.time()
            using = " and ".join(f"{a['name']} {a['gb']:.1f} GB" for a in top)
            self.ask("memory", f"Memory is nearly full. {using}. Should I close one?", [f"Close {a['name']}" for a in top] + ["Not now"])

    def _morning(self) -> None:
        """The day's summary, once, just after the owner first speaks to JARVIS in the morning."""
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        if not (4 <= now.hour < 12 and 5 < time.time() - self.last_chat < 120) or self.app.db.get_setting("last_briefing") == today:
            return
        from .automation import briefing_text

        self.app.db.set_setting("last_briefing", today)
        self.app.proactive.announce("Daily briefing", "Good morning. " + briefing_text(self.app), "briefing")

    def _follow_up(self) -> None:
        now, asked = time.time(), self.app.db.get_setting("followed_up", [])
        for t in self.app.db.query("SELECT id, title FROM dev_tasks WHERE reminded=1 AND status!='done' AND due<=? AND due>=? ORDER BY due DESC",
                                   (now - 2 * 3600, now - 24 * 3600)):
            if t["id"] not in asked:
                self.app.db.set_setting("followed_up", (asked + [t["id"]])[-200:])
                self.ask("task", f"Earlier I reminded you: {t['title']}. Did you do it?", ["Yes, done", "Remind me in an hour", "Not now"], t["id"])
                return

    def is_answer(self, text: str) -> bool:
        """Whether speech heard after a question we asked unprompted answers it (or is an ordinary yes, no or stop)."""
        from .app import AFFIRM, DENY, STOP

        return any(p.match(text) for p in (YES, NOT_NOW, HOUR, STOP_ASKING, WHAT_CLOSE, CLOSE, AFFIRM, DENY, STOP))

    # -- the user's own words -----------------------------------------------------------------------------------------
    async def answer(self, text: str, message_id: str) -> str | None:
        """A reply when the words are for us, else None and the normal assistant takes them."""
        db, offer = self.app.db, self.current()
        if offer and offer["kind"] == "task":
            if YES.match(text) or HOUR.match(text) or NOT_NOW.match(text):
                self.clear()
                if HOUR.match(text):
                    db.update("dev_tasks", offer["data"], due=time.time() + 3600, reminded=0)
                    db.set_setting("followed_up", [i for i in db.get_setting("followed_up", []) if i != offer["data"]])
                    return "I'll remind you in an hour."
                if YES.match(text):
                    db.update("dev_tasks", offer["data"], status="done", updated=time.time())
                    return "Marked as done."
                return "Okay."
        if STOP_ASKING.match(text):
            db.set_setting("care_ask", False)
            self.clear()
            return 'Okay, I won\'t ask about memory. Say "ask me about memory again" to turn it back on.'
        if ASK_AGAIN.match(text):
            db.set_setting("care_ask", True)
            return "Okay, I'll ask when memory is nearly full."
        if offer and offer["kind"] == "memory":
            if NOT_NOW.match(text):
                self.clear()
                return "Okay."
            if YES.match(text):
                return "Which one? " + " or ".join(c for c in offer["choices"][:-1]) + "."
        if WHAT_CLOSE.match(text):
            top = (await asyncio.to_thread(open_apps))[:5]
            if not top:
                return "I can't see any open apps."
            self.offer = {"kind": "memory", "question": "What should I close?", "until": time.time() + OFFER_FOR, "data": None,
                          "choices": [f"Close {a['name']}" for a in top[:2]] + ["Not now"]}
            self.app.bus.emit("assistant.offer", question=self.offer["question"], choices=self.offer["choices"])
            free = psutil.virtual_memory().available / 1e9
            return f"{free:.1f} GB is free. Using the most: " + ", ".join(f"{a['name']} {a['gb']:.1f} GB" for a in top) + ". Which should I close?"
        if m := CLOSE.match(text):
            want = _key(m.group(1))
            app = next((a for a in await asyncio.to_thread(open_apps) if want in (a["key"], _key(a["name"]))), None)
            if app:
                if UNVERIFIED_VOICE.get():
                    return "I couldn't confirm that was you, so I haven't closed anything."
                if offer and offer["kind"] == "memory":
                    self.clear()
                close_windows(app["windows"])
                await asyncio.sleep(3)
                if any(a["key"] == app["key"] for a in await asyncio.to_thread(open_apps)):
                    return f"I asked {app['name']} to close, but it's still open. It may be asking you to save something."
                return f"Closed {app['name']}."
        if self.noted and time.time() - self.noted_at < 600 and FORGET.match(text):
            for i in self.noted:
                self.app.memory.forget(i)
            self.noted = []
            return "Forgotten."
        if ABOUT_ME.match(text):
            items = self.app.memory.all()[:15]
            return "Here's what I remember:\n" + "\n".join(f"- {i['content']}" for i in items) if items else "I don't have anything saved about you yet."
        if m := SAID.match(text):
            return self._said(m.group(1) or "", (m.group(2) or "").lower(), message_id)
        return None

    def _said(self, topic: str, day: str, message_id: str) -> str:
        sql, args = "SELECT content, created FROM messages WHERE role='user' AND id!=?", [message_id]
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        if day:
            start = midnight - timedelta(days=1) if day == "yesterday" else midnight
            sql, args = sql + " AND created>=? AND created<?", args + [start.timestamp(), (start + timedelta(days=1)).timestamp()]
        for word in re.findall(r"\w{3,}", topic):
            sql, args = sql + " AND content LIKE ?", args + [f"%{word}%"]
        rows = [r for r in self.app.db.query(sql + " ORDER BY created DESC LIMIT 20", args) if not SAID.match(r["content"])][:6]
        if not rows:
            return "I can't find anything like that in our chats."
        return "You said:\n" + "\n".join(f"- {datetime.fromtimestamp(r['created']):%a %d %b %H:%M}: {r['content'][:160]}" for r in reversed(rows))

    def past(self, text: str, conversation_id: str) -> list[str]:
        """Things the user said in earlier chats that bear on a question about themselves."""
        if not (re.search(r"\b(my|i|we)\b", text, re.I) and (text.endswith("?") or re.match(r"\W*(what|when|where|who|which|how|did|do|have)\b", text, re.I))):
            return []
        found = [h for h in search_conversations(self.app.db, text, 12) if h["role"] == "user" and h["conversation_id"] != conversation_id][:3]
        rows = [self.app.db.one("SELECT content, created FROM messages WHERE id=?", (h["id"],)) for h in found]
        return [f"- {datetime.fromtimestamp(r['created']):%d %b}: {r['content'][:160]}" for r in rows if r]

    def noted_now(self, ids: list[str]) -> None:
        self.noted, self.noted_at = ids, time.time()

    def hold_model(self) -> bool:
        """True while the model should not be loaded ahead of need: it was given back for memory, or memory is full now."""
        if self.unloaded and psutil.virtual_memory().available >= RELOAD_NEEDS:
            self.unloaded = False
        return self.unloaded or psutil.virtual_memory().percent >= LOW_PERCENT

    def problem(self) -> str:
        """Why JARVIS may not be answering, in one line; empty when all is well."""
        voice = self.app.voice.status()
        if voice.get("error"):
            return str(voice["error"])
        if voice.get("running") and not voice.get("speech_model_ready", True):
            return "Still loading the speech models."
        if self.app.llm.current().name == "offline" and self.app.llm.primary.name != "offline":
            return "The language model isn't available, so only built-in commands work."
        if psutil.virtual_memory().percent >= LOW_PERCENT:
            return "Memory is nearly full, so answers will be slow."
        return ""
