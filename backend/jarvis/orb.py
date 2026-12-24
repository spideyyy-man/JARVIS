"""The floating icon: a kolam - one unbroken line looping around four dots, - on a peacock disc.

Design (2026-12-25; the owner asked for a personal agent's own colour and symbol, not the five bars again). The line and
dots carry the state by their motion: a still kolam with a slow glint while waiting, dots that swell with the voice while
listening or speaking, a marigold stroke running along the line while thinking or working. Red is an error, grey is off,
an amber edge and badge means an action waits for approval. Other colours belong to the projects: at rest each dot takes a
project's colour, and pulses while that project's AIs are working.

`render(state)` is pure (unit-tested); `LayeredWindow` only presents a finished frame.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter

SIZE = 72  # window size in px (disc + room for its shadow and the badge)
D = 56  # the disc
SS = 3  # supersampling factor
R = 12.0  # one unit of the kolam, in px
K = 0.85  # how far the line loops out around each dot
DOTS = ((0.0, -1.15), (1.15, 0.0), (0.0, 1.15), (-1.15, 0.0))
DOT = 0.21  # a resting dot's radius, in units

WHITE = (244, 241, 228)
COLORS = {"idle": WHITE, "waiting": WHITE, "listening": WHITE, "recording": WHITE, "transcribing": WHITE, "thinking": WHITE,
          "executing": WHITE, "speaking": WHITE, "following": WHITE,  # following = conversation mode (no wake word needed)
          "error": (248, 113, 113), "offline": (100, 116, 112), "loading": (156, 172, 167)}
AMBER = (245, 158, 11)
MARIGOLD = (242, 170, 31)
FACE, EDGE = (15, 59, 55), (168, 204, 194)
_CACHE: dict = {}
_LOOP = tuple((math.cos(t) + K * math.cos(3 * t), math.sin(t) - K * math.sin(3 * t))
              for t in (i / 180 * math.tau for i in range(180)))


@dataclass
class OrbState:
    state: str = "waiting"
    t: float = 0.0  # seconds, for animation
    color: tuple[float, float, float] = COLORS["waiting"]  # current (eased) colour
    approval: bool = False
    timer: float | None = None  # fraction of the soonest timer still to go: an edge arc that shrinks as it runs down
    # projects with AIs working on them, as ((r, g, b), total AIs, working AIs): the resting dots take their colours
    projects: tuple = ()
    level: float | None = None  # microphone loudness 0..1 while hearing
    hover: bool = False


def swell(state: str, t: float, level: float | None = None) -> float:
    """How far (0..1) the dots are swollen this instant - the voice in the icon."""
    if level is not None and state in ("listening", "recording", "following"):
        return min(1.0, level)
    if state in ("listening", "recording", "speaking"):
        return abs(math.sin(t * (9.0 if state == "speaking" else 6.0)) * math.cos(t * 2.6))
    if state == "following":
        return 0.3 * (0.5 + 0.5 * math.sin(t * 3.0))
    return 0.0


def ease_color(current, target, k: float = 0.12) -> tuple[float, float, float]:
    return tuple(c + (t - c) * k for c, t in zip(current, target))


def _disc(s: int, inset: float = 0.0, dy: float = 0.0) -> tuple:
    c, r = s / 2, (D / 2 - inset) * SS
    return (c - r, c - r + dy, c + r, c + r + dy)


def _base() -> Image.Image:
    """Shadow, face and edge: drawn once."""
    if "base" not in _CACHE:
        s = SIZE * SS
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(img).ellipse(_disc(s, dy=2 * SS), fill=(0, 0, 0, 120))
        img = img.filter(ImageFilter.GaussianBlur(2.6 * SS))
        face = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(face).ellipse(_disc(s), fill=(*FACE, 255))
        img.alpha_composite(face)
        # ImageDraw on RGBA replaces pixels, so anything translucent goes on its own layer and is blended
        line = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(line).ellipse(_disc(s, 0.4), outline=(*EDGE, 90), width=SS)
        img.alpha_composite(line)
        _CACHE["base"] = img
    return _CACHE["base"]


def render(o: OrbState) -> Image.Image:
    """One frame (RGBA, SIZE x SIZE) for the given state and time."""
    s, c, t = SIZE * SS, SIZE * SS / 2, o.t
    col = tuple(int(v) for v in o.color)
    img = _base().copy()
    pts = [(c + x * R * SS, c + y * R * SS) for x, y in _LOOP]
    busy = o.state in ("thinking", "transcribing", "loading", "executing")
    layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.line(pts + pts[:2], fill=(*col, 110 if busy else 235), width=int(1.7 * SS), joint="curve")
    if o.hover:  # the pointer is on it: the edge lights up, so it reads as something to press
        d.ellipse(_disc(s, 0.4), outline=(*EDGE, 220), width=int(1.5 * SS))
    img.alpha_composite(layer)
    d = ImageDraw.Draw(img)  # everything below is opaque, or sits on its own layer
    if busy or o.state in ("waiting", "idle"):  # a stroke running along the line; at rest a short, slow glint
        head = int(t * (150 if o.state == "executing" else 80 if busy else 16)) % len(pts)
        run = [pts[(head - i) % len(pts)] for i in range(30 if busy else 8)]
        d.line(run, fill=(*(MARIGOLD if busy else col), 255), width=int((2.6 if busy else 2.2) * SS), joint="curve")
    k = swell(o.state, t, o.level)
    projects = o.projects[:len(DOTS)] if o.state in ("waiting", "idle") and not o.approval else ()
    for i, (x, y) in enumerate(DOTS):
        fill, r = col, DOT * (1 + 0.7 * k * (0.6 + 0.4 * abs(math.sin(t * 7 + i * 1.9))))
        if i < len(projects):
            fill, _total, working = projects[i]
            r = DOT * (1.25 + (0.35 * abs(math.sin(t * 2.4 + i)) if working else 0.0))
        cx, cy, pr = c + x * R * SS, c + y * R * SS, r * R * SS
        d.ellipse((cx - pr, cy - pr, cx + pr, cy + pr), fill=(*fill, 255))
    if o.timer is not None:  # countdown: an arc on the edge, shrinking as it runs down
        d.arc(_disc(s, 1.6), -90, -90 + 360 * max(0.04, o.timer), fill=(*MARIGOLD, 255), width=int(2 * SS))
    if o.approval:  # something needs the owner: a breathing amber edge and a badge
        a_k = 0.5 + 0.5 * (0.5 + 0.5 * math.sin(t * 4))
        layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        a = ImageDraw.Draw(layer)
        a.ellipse(_disc(s, 0.2), outline=(*AMBER, int(255 * a_k)), width=int(2 * SS))
        bx, by, br = c + D * 0.36 * SS, c - D * 0.36 * SS, 5 * SS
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
