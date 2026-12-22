"""The voice as the keyboard: dictation and a few plain keys, run from the owner's own spoken words.

Only VoiceService calls this (never a tool or a model), so nothing waits for approval. The desktop_control capability
still applies, and only the exact phrases below act."""
from __future__ import annotations

import re
import time

from .tools.registry import ToolContext

DICTATION_IDLE = 60.0  # dictation ends by itself after this long without speech
START = re.compile(r"(?:start|begin) (?:dictation|dictating|typing)|take dictation")
STOP = re.compile(r"(?:stop|end|finish) (?:the )?(?:dictation|dictating|typing)")


def _keys(combo: str) -> tuple[str, dict]:
    return "press_keys", {"keys": combo}


COMMANDS = {
    "scroll down": ("mouse_scroll", {"amount": -5}), "scroll up": ("mouse_scroll", {"amount": 5}),
    "page down": _keys("pagedown"), "page up": _keys("pageup"), "go back": _keys("alt+left"),
    "copy": _keys("ctrl+c"), "paste": _keys("ctrl+v"), "cut": _keys("ctrl+x"), "undo": _keys("ctrl+z"), "redo": _keys("ctrl+y"),
    "select all": _keys("ctrl+a"), "save": _keys("ctrl+s"), "new tab": _keys("ctrl+t"), "next tab": _keys("ctrl+tab"),
    "previous tab": _keys("ctrl+shift+tab"), "switch window": _keys("alt+tab"), "show desktop": _keys("win+d"),
    "press enter": _keys("enter"), "press escape": _keys("esc"), "press tab": _keys("tab"),
}


class Hands:
    def __init__(self, app):
        self.app, self.until, self.typed = app, 0.0, 0

    def dictating(self) -> bool:
        return time.time() < self.until

    @staticmethod
    def _plain(text: str) -> str:
        return re.sub(r"^(?:jarvis\W+)?(?:please )?|[.!?,]+$", "", text.strip().lower()).strip()

    def wants(self, text: str) -> bool:
        """Would act() treat this as typing or a key?"""
        said = self._plain(text)
        return self.dictating() or said in COMMANDS or bool(START.fullmatch(said))

    def act(self, text: str) -> str | None:
        """None: not a keyboard request. "": done. Anything else: say it to the user."""
        said = self._plain(text)
        on = self.dictating()
        if on and STOP.fullmatch(said):
            self.until = 0.0
            return ""
        start = not on and bool(START.fullmatch(said))
        if not (on or start or said in COMMANDS):
            return None
        if not self.app.capabilities().get("desktop_control"):
            self.until = 0.0
            return "Turn on desktop control in Settings first."
        if start:
            self.until, self.typed = time.time() + DICTATION_IDLE, 0
            return ""
        if on and said in ("delete that", "scratch that"):
            for _ in range(self.typed):
                self._run("press_keys", {"keys": "backspace"}, log=False)
            self.typed = 0
        elif on and said == "new line":
            self._run("press_keys", {"keys": "shift+enter"})  # plain enter would send a chat message
            self.typed = 0
        elif said in COMMANDS:
            self._run(*COMMANDS[said])
            self.typed = 0
        else:
            words = text.strip() + " "
            self._run("type_text", {"text": words})
            self.typed = len(words)
        if on:
            self.until = time.time() + DICTATION_IDLE
        return ""

    def _run(self, tool: str, args: dict, log: bool = True) -> None:
        ctx = ToolContext(self.app, agent="voice", actor="voice", task_id=None, conversation_id=None)
        self.app.tools.get(tool).handler(ctx, **args)
        if log:  # what was dictated is not written to the audit log, only how much
            safe = {"typed_chars": len(args["text"])} if tool == "type_text" else args
            self.app.audit.record(actor="voice", tool=tool, level="confirm", decision="spoken-command", args=safe, outcome="ok")
