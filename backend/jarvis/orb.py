"""The floating icon: a small dark capsule holding five bars - a voice, drawn.

Design (2026-12-23; the owner: the ringed puck was "very worst"): one solid capsule with a fine light edge, readable on
dark and light desktops. No glow. The five bars carry the state by their motion: dots with one slow swell while waiting,
tall and uneven while listening or speaking, a travelling wave while thinking, a stepping bar while working. JARVIS is
white, and ultramarine while it hears you (the bars then follow the microphone); red is an error, grey is off, an amber edge and badge means an action waits for approval. Other colours belong to
the projects: at rest each dot takes a project's colour, and bobs while that project's AIs are working.

`render(state)` is pure (unit-tested); `LayeredWindow` only presents a finished frame.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter

SIZE = 72  # window size in px (capsule + room for its shadow and the badge)
W, H = 60, 36  # the capsule
SS = 3  # supersampling factor
BARS = 5
BAR_W, BAR_GAP, BAR_MAX = 4.6, 9.0, 20.0

WHITE = (236, 239, 246)
HEAR = (150, 164, 255)  # "I am hearing you": told apart from speaking at a glance, not only by motion
COLORS = {"idle": WHITE, "waiting": WHITE, "listening": HEAR, "recording": HEAR, "transcribing": WHITE, "thinking": WHITE,
          "executing": WHITE, "speaking": WHITE, "following": HEAR,  # following = conversation mode (no wake word needed)
          "error": (248, 113, 113), "offline": (100, 107, 122), "loading": (156, 163, 178)}
AMBER = (245, 158, 11)
FACE, EDGE = (27, 30, 39), (203, 209, 225)
_CACHE: dict = {}


@dataclass
class OrbState:
    state: str = "waiting"
    t: float = 0.0  # seconds, for animation
    color: tuple[float, float, float] = COLORS["waiting"]  # current (eased) colour
    approval: bool = False
    timer: float | None = None  # fraction of the soonest timer still to go: a line that shrinks as it runs down
    # projects with AIs working on them, as ((r, g, b), total AIs, working AIs): the resting dots take their colours
    projects: tuple = ()
    level: float | None = None  # microphone loudness 0..1 while hearing
    hover: bool = False
    levels: tuple = ()  # bar heights eased by the caller, so a change of state glides; empty = this instant's


def bar_levels(state: str, t: float, level: float | None = None) -> list[float]:
    """Height (0 = a dot, 1 = full) of each bar - the icon's whole animation."""
    n = range(BARS)
    if level is not None and state in ("listening", "recording", "following"):
        return [0.1 + 0.9 * min(1.0, level) * (0.45 + 0.55 * abs(math.sin(t * 11 + i * 1.9))) for i in n]
    if state in ("listening", "recording", "speaking"):
        speed = 9.0 if state == "speaking" else 6.0
        return [0.15 + 0.85 * abs(math.sin(t * speed + i * 1.9) * math.cos(t * speed * 0.43 + i * 0.7)) for i in n]
    if state == "following":
        return [0.12 + 0.3 * (0.5 + 0.5 * math.sin(t * 3.0 - i * 0.9)) for i in n]
    if state in ("thinking", "transcribing", "loading"):
        return [0.55 * max(0.0, math.sin(t * 5.0 - i * 0.9)) ** 2 for i in n]
    if state == "executing":
        step = int(t * 7) % BARS
        return [0.75 if i == step else 0.2 for i in n]
    if state == "error":
        return [0.3] * BARS
    if state == "offline":
        return [0.0] * BARS
    head = (t * 1.6) % (BARS + 4)  # waiting: one small swell passes, then quiet
    return [0.22 * max(0.0, 1.0 - abs(head - i)) for i in n]


def ease_color(current, target, k: float = 0.12) -> tuple[float, float, float]:
    return tuple(c + (t - c) * k for c, t in zip(current, target))


def _capsule(s: int, inset: float = 0.0, dy: float = 0.0) -> tuple:
    c = s / 2
    return (c - (W / 2 - inset) * SS, c - (H / 2 - inset) * SS + dy, c + (W / 2 - inset) * SS, c + (H / 2 - inset) * SS + dy)


def _base() -> Image.Image:
    """Shadow, face and edge: drawn once."""
    if "base" not in _CACHE:
        s = SIZE * SS
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(img).rounded_rectangle(_capsule(s, dy=2 * SS), radius=H / 2 * SS, fill=(0, 0, 0, 120))
        img = img.filter(ImageFilter.GaussianBlur(2.6 * SS))
        face = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(face).rounded_rectangle(_capsule(s), radius=H / 2 * SS, fill=(*FACE, 255))
        img.alpha_composite(face)
        # ImageDraw on RGBA replaces pixels, so anything translucent goes on its own layer and is blended
        line = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(line).rounded_rectangle(_capsule(s, 0.4), radius=H / 2 * SS, outline=(*EDGE, 80), width=SS)
        img.alpha_composite(line)
        _CACHE["base"] = img
    return _CACHE["base"]


def render(o: OrbState) -> Image.Image:
    """One frame (RGBA, SIZE x SIZE) for the given state and time."""
    s, c, t = SIZE * SS, SIZE * SS / 2, o.t
    col = tuple(int(v) for v in o.color)
    img = _base().copy()
    d = ImageDraw.Draw(img)  # everything below is opaque, or sits on its own layer
    if o.hover:  # the pointer is on it: the edge lights up, so it reads as something to press
        layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle(_capsule(s, 0.4), radius=H / 2 * SS, outline=(*EDGE, 200), width=int(1.3 * SS))
        img.alpha_composite(layer)
        d = ImageDraw.Draw(img)
    levels = o.levels or bar_levels(o.state, t, o.level)
    projects = o.projects[:BARS] if o.state in ("waiting", "idle") and not o.approval else ()
    first = (BARS - len(projects)) // 2
    for i, level in enumerate(levels):
        fill = col
        if first <= i < first + len(projects):
            rgb, _total, working = projects[i - first]
            fill = rgb
            level = 0.3 * abs(math.sin(t * 2.4 + i)) if working else 0.0
        x, w = c + (i - (BARS - 1) / 2) * BAR_GAP * SS, BAR_W * SS
        h = w + (BAR_MAX * SS - w) * min(1.0, level)
        d.rounded_rectangle((x - w / 2, c - h / 2, x + w / 2, c + h / 2), radius=w / 2, fill=(*fill, 255))
    if o.timer is not None:  # countdown: a line along the bottom, shrinking towards the middle
        half = 18 * SS * max(0.04, o.timer)
        d.rounded_rectangle((c - half, c + 13 * SS, c + half, c + 14.6 * SS), radius=SS, fill=(*WHITE, 255))
    if o.approval:  # something needs the owner: a breathing amber edge and a badge
        k = 0.5 + 0.5 * (0.5 + 0.5 * math.sin(t * 4))
        layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        a = ImageDraw.Draw(layer)
        a.rounded_rectangle(_capsule(s, 0.2), radius=H / 2 * SS, outline=(*AMBER, int(255 * k)), width=int(1.8 * SS))
        bx, by, br = c + (W / 2 - 4) * SS, c - (H / 2 - 2) * SS, 5 * SS
        a.ellipse((bx - br, by - br, bx + br, by + br), fill=(*AMBER, 255), outline=(*FACE, 255), width=SS)
        img.alpha_composite(layer)
    return img.resize((SIZE, SIZE), Image.LANCZOS)


class LayeredWindow:
    """Shows RGBA frames on a Windows top-level window with per-pixel alpha (UpdateLayeredWindow). Fully transparent
    pixels let clicks through; the orb itself receives them."""

    def __init__(self, hwnd: int, size: int = SIZE):
        import ctypes
        from ctypes import wintypes

        self.ct, self.size = ctypes, size
        u, g = ctypes.windll.user32, ctypes.windll.gdi32
        self.u, self.g = u, g
        u.GetDC.restype = wintypes.HDC
        u.GetDC.argtypes = [wintypes.HWND]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateDIBSection.restype = wintypes.HBITMAP
        g.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte), ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

        u.UpdateLayeredWindow.restype = wintypes.BOOL
        u.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.c_void_p, ctypes.POINTER(wintypes.SIZE), wintypes.HDC,
                                          ctypes.POINTER(wintypes.POINT), wintypes.COLORREF, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
        self.hwnd = hwnd
        ex = u.GetWindowLongPtrW(hwnd, -20)  # GWL_EXSTYLE
        u.SetWindowLongPtrW(hwnd, -20, ex | 0x00080000 | 0x00000080)  # WS_EX_LAYERED | WS_EX_TOOLWINDOW (no taskbar button)
        self.screen = u.GetDC(None)
        self.mem = g.CreateCompatibleDC(self.screen)
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), size, -size, 1, 32, 0, 0, 0, 0, 0, 0)
        self.bits = ctypes.c_void_p()
        self.bmp = g.CreateDIBSection(self.screen, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0)
        if not self.bmp:
            raise OSError("CreateDIBSection failed")
        g.SelectObject(self.mem, self.bmp)
        self.size_s = wintypes.SIZE(size, size)
        self.src = wintypes.POINT(0, 0)
        self.blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, per-pixel alpha (AC_SRC_ALPHA)

    def show(self, img: Image.Image) -> bool:
        import numpy as np

        a = np.asarray(img, dtype=np.uint16)
        alpha = a[..., 3:4]
        rgb = (a[..., :3] * alpha + 127) // 255  # premultiplied, as UpdateLayeredWindow requires
        bgra = np.concatenate([rgb[..., ::-1], alpha], axis=2).astype(np.uint8)
        self.ct.memmove(self.bits, bgra.tobytes(), self.size * self.size * 4)
        return bool(self.u.UpdateLayeredWindow(self.hwnd, self.screen, None, self.ct.byref(self.size_s), self.mem,
                                               self.ct.byref(self.src), 0, self.ct.byref(self.blend), 2))  # ULW_ALPHA
