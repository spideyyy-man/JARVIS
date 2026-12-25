"""The voice as the keyboard: dictation and a few plain keys, run from the owner's own spoken words.

Only VoiceService calls this (never a tool or a model), so nothing waits for approval. The desktop_control capability
still applies, and only the exact phrases below act."""
from __future__ import annotations

import json
import platform
import re
import subprocess
import sys
import time

from .numbers import SHOW_SECONDS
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
    "press up": _keys("up"), "press down": _keys("down"), "press left": _keys("left"), "press right": _keys("right"),
    "go to the top": _keys("ctrl+home"), "go to the bottom": _keys("ctrl+end"), "scroll to the top": _keys("ctrl+home"),
    "scroll to the bottom": _keys("ctrl+end"), "refresh": _keys("f5"), "find on page": _keys("ctrl+f"), "new window": _keys("ctrl+n"),
    "close tab": _keys("ctrl+w"), "close window": _keys("alt+f4"), "close this window": _keys("alt+f4"),
    "zoom in": _keys("ctrl+="), "zoom out": _keys("ctrl+-"), "reset zoom": _keys("ctrl+0"),
    "snap left": _keys("win+left"), "snap right": _keys("win+right"), "task view": _keys("win+tab"), "open start menu": _keys("win"),
    "take a screenshot": _keys("win+printscreen"),
}
SAID_AFTER = {"take a screenshot": "Screenshot saved in your Pictures folder."}
# ShowWindow codes: Win+Down only un-maximises a maximised window, so ask Windows directly
WINDOW = {f"{verb}{end}": code for verb, code in (("minimize", 6), ("minimise", 6), ("maximize", 3), ("maximise", 3))
          for end in (" window", " this window", " the window")}
NUMBERS = {"show numbers", "hide numbers"}
CLICKABLE = {"Button", "Hyperlink", "MenuItem", "TabItem", "ListItem", "CheckBox", "RadioButton", "Edit", "ComboBox", "TreeItem", "SplitButton"}
WORDS = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
PICK = re.compile(r"(?:click |press )?(?:on )?(?:number )?(\d{1,2}|" + "|".join(WORDS) + ")")
# closing and sending: with "only me" on, the voice must be recognised, not merely not ruled out
RISKY = {"press enter", "start dictation", "start typing", "take dictation", "close tab", "close window", "close this window"}


class Hands:
    def __init__(self, app):
        self.app, self.until, self.typed = app, 0.0, 0
        self.spots, self.spots_until, self._overlay = [], 0.0, None

    def numbers_left(self) -> float:
        """Seconds the numbers stay on screen (0: none)."""
        return max(0.0, self.spots_until - time.time())

    def hide_numbers(self) -> None:
        self.spots_until = 0.0
        if self._overlay:
            self._overlay.kill()
            self._overlay = None

    def _picked(self, said: str) -> dict | None:
        m = PICK.fullmatch(said) if self.numbers_left() and not self.dictating() else None
        if not m:
            return None
        n = int(m[1]) if m[1].isdigit() else WORDS.index(m[1]) + 1
        return self.spots[n - 1] if 1 <= n <= len(self.spots) else None

    def _show_numbers(self) -> str:
        self.hide_numbers()
        if not self.app.capabilities().get("screen_access"):
            return "Turn on screen access in Settings first."
        spots = [c for c in self.app.ui_controls() if c["type"] in CLICKABLE][:60]
        if not spots:
            return "I can't find anything to number in this window."
        self._overlay = subprocess.Popen([sys.executable, "-m", "jarvis.numbers"], stdin=subprocess.PIPE, text=True)
        self._overlay.stdin.write(json.dumps([[c["x"], c["y"]] for c in spots]))
        self._overlay.stdin.close()
        self.spots, self.spots_until = spots, time.time() + SHOW_SECONDS
        return ""

    def dictating(self) -> bool:
        return time.time() < self.until

    @staticmethod
    def _plain(text: str) -> str:
        return re.sub(r"^(?:(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))\W+)?(?:please )?|[.!?,]+$", "", text.strip().lower()).strip()

    def wants(self, text: str) -> bool:
        """Would act() treat this as typing or a key?"""
        said = self._plain(text)
        return self.dictating() or said in COMMANDS or said in WINDOW or said in NUMBERS or bool(START.fullmatch(said) or self._picked(said))

    def act(self, text: str) -> str | None:
        """None: not a keyboard request. "": done. Anything else: say it to the user."""
        said = self._plain(text)
        on = self.dictating()
        if on and STOP.fullmatch(said):
            self.until = 0.0
            return ""
        start = not on and bool(START.fullmatch(said))
        spot = self._picked(said)
        if not (on or start or spot or said in COMMANDS or said in WINDOW or said in NUMBERS):
            return None
        if not self.app.capabilities().get("desktop_control"):
            self.until = 0.0
            return "Turn on desktop control in Settings first."
        if start:
            self.until, self.typed = time.time() + DICTATION_IDLE, 0
            return ""
        reply = ""
        if spot:
            self.hide_numbers()
            self._run("mouse_click", {"x": spot["x"] + spot["w"] // 2, "y": spot["y"] + spot["h"] // 2})
        elif said == "show numbers":
            reply = self._show_numbers()
        elif said == "hide numbers":
            self.hide_numbers()
        elif said in WINDOW:
            self._show_window(WINDOW[said])
        elif on and said in ("delete that", "scratch that"):
            for _ in range(self.typed):
                self._run("press_keys", {"keys": "backspace"}, log=False)
            self.typed = 0
        elif on and said == "new line":
            self._run("press_keys", {"keys": "shift+enter"})  # plain enter would send a chat message
            self.typed = 0
        elif said in COMMANDS:
            self._run(*COMMANDS[said])
            reply = SAID_AFTER.get(said, "")
            self.typed = 0
        else:
            words = text.strip() + " "
            self._run("type_text", {"text": words})
            self.typed = len(words)
        if on:
            self.until = time.time() + DICTATION_IDLE
        return reply

    def _show_window(self, code: int) -> None:
        if platform.system() == "Windows":
            import ctypes

            ctypes.windll.user32.ShowWindow(ctypes.windll.user32.GetForegroundWindow(), code)
            self.app.audit.record(actor="voice", tool="window", level="confirm", decision="spoken-command", args={"show": code}, outcome="ok")

    def _run(self, tool: str, args: dict, log: bool = True) -> None:
        ctx = ToolContext(self.app, agent="voice", actor="voice", task_id=None, conversation_id=None)
        self.app.tools.get(tool).handler(ctx, **args)
        if log:  # what was dictated is not written to the audit log, only how much
            safe = {"typed_chars": len(args["text"])} if tool == "type_text" else args
            self.app.audit.record(actor="voice", tool=tool, level="confirm", decision="spoken-command", args=safe, outcome="ok")
