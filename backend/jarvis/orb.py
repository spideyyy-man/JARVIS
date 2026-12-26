"""The floating icon: Spideyy, a small 3D spider-hero who acts out what the assistant is doing.

The owner asked for him (2026-12-25), lean, in a red and blue suit, and small (2026-12-26). At rest only his mask shows; after three
seconds his body grows out of it, he looks around, and he folds back into the mask - always in the same space. Under the pointer his
spider-sense goes off in front of a warp. A hand behind the ear while listening, chin in hand while thinking, shooting webs while
working, talking with his hands, hopping with both arms up when an action needs a yes, slumped on an error, a grey mask when off.
He is modelled and animated in Blender (art/spideyy.py) and played here as finished frames (assets/spideyy), so no 3D runs
on the owner's laptop. The strip under him: how loud he hears you, else the soonest timer, else a dot per project AIs are working on.

`render(state)` is pure (unit-tested); `LayeredWindow` only presents a finished frame.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

SIZE = 64  # window size in px
ART = 56  # his own box in it; the strip under him takes the rest
SS = 3  # supersampling of what is drawn around him
ASSETS = Path(__file__).parent / "assets" / "spideyy"
FPS = {"face": 12, "grow": 24, "idle": 15, "hover": 15, "listen": 15, "think": 12, "work": 16, "talk": 15, "alert": 14, "oops": 12}
ACTS = {"recording": "listen", "listening": "listen", "following": "listen", "transcribing": "think", "thinking": "think",
        "executing": "work", "speaking": "talk", "error": "oops"}  # everything else: idle

RED, BLUE, INK = (226, 26, 38), (28, 49, 128), (8, 8, 26)
AMBER = (245, 158, 11)
COLORS = {**dict.fromkeys(("idle", "waiting", "listening", "recording", "transcribing", "thinking", "executing", "speaking",
                           "following"), RED),  # following = conversation mode (no wake word needed)
          "error": (248, 113, 113), "offline": (120, 113, 115), "loading": (160, 150, 152)}
FACE_S, PERCH_S = 3.0, 6.4  # at rest: only the mask, then the whole body (two rounds of "idle")
POP_S = 0.22  # a new act starts with a small spring


@dataclass
class OrbState:
    state: str = "waiting"
    t: float = 0.0  # seconds, for animation
    start: float = 0.0  # t when the current act began
    approval: bool = False
    timer: float | None = None  # fraction of the soonest timer still to go: a bar under him that shrinks
    # projects with AIs working on them, as ((r, g, b), total AIs, working AIs)
    projects: tuple = ()
    level: float | None = None  # microphone loudness 0..1 while hearing
    hover: bool = False


def act(o: OrbState) -> str:
    """Which clip plays now."""
    if o.approval:
        return "alert"
    clip = ACTS.get(o.state, "idle")
    return "hover" if clip == "idle" and o.hover and o.state in ("waiting", "idle") else clip


@lru_cache(maxsize=None)
def frames(clip: str, grey: bool = False) -> list[Image.Image]:
    strip = Image.open(ASSETS / f"{clip}.webp").convert("RGBA")
    cell = strip.height
    out = []
    for i in range(strip.width // cell):
        f = strip.crop((i * cell, 0, (i + 1) * cell, cell)).resize((ART, ART), Image.LANCZOS)
        if grey:
            a = f.getchannel("A")
            f = f.convert("L").convert("RGBA")
            f.putalpha(a.point(lambda v: v * 7 // 10))
        # An almost invisible body around him takes the clicks that fall between his arms and legs
        body = Image.new("L", (ART, ART), 0)
        ImageDraw.Draw(body).ellipse(f.getchannel("A").point(lambda v: 255 * (v > 40)).getbbox(), fill=2)
        f.putalpha(ImageChops.lighter(f.getchannel("A"), body))
        out.append(f)
    return out


def resting(age: float) -> tuple[str, int]:
    """(clip, frame) while nothing is going on: mask, the body grows out, a look around, back into the mask."""
    grow_s = 24 / FPS["grow"]
    t = age % (FACE_S + PERCH_S + 2 * grow_s)
    for clip, lasts in (("face", FACE_S), ("grow", grow_s), ("idle", PERCH_S)):
        if t < lasts:
            return clip, int(t * FPS[clip])
        t -= lasts
    return "grow", max(0, 23 - int(t * FPS["grow"]))


def render(o: OrbState) -> Image.Image:
    """One frame (RGBA, SIZE x SIZE) for the given state and time."""
    clip, age = act(o), max(0.0, o.t - o.start)
    grey = o.state in ("offline", "loading") and not o.approval
    playing, n = ("face", 0) if grey else resting(age) if clip == "idle" else (clip, int(age * FPS[clip]))
    reel = frames(playing, grey)
    him = reel[n % len(reel)]
    if age < POP_S:
        k = round(ART * (1 - 0.16 * math.cos(age / POP_S * math.pi * 0.75) * (1 - age / POP_S)))
        him = him.resize((k, k), Image.BILINEAR)
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    img.paste(him, ((SIZE - him.width) // 2, max(0, ART - him.height)))
    hearing = o.level is not None and clip == "listen"
    projects = o.projects[:6] if o.state in ("waiting", "idle") and not o.approval else ()
    if not (hearing or projects or o.approval or o.timer is not None):
        return img
    layer = Image.new("RGBA", (SIZE * SS, SIZE * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    def dot(x, y, r, fill):
        d.ellipse([v * SS for v in (x - r, y - r, x + r, y + r)], fill=(*fill, 255), outline=(*INK, 255), width=SS)

    share = min(1.0, o.level) if hearing else o.timer
    if share is not None:
        d.rounded_rectangle([v * SS for v in (8, SIZE - 7, SIZE - 8, SIZE - 1)], 3 * SS, fill=(*BLUE, 235), outline=(*INK, 255), width=SS)
        d.rounded_rectangle([v * SS for v in (9, SIZE - 6, 13 + (SIZE - 22) * max(0.0, min(1.0, share)), SIZE - 2)], 2 * SS, fill=(*RED, 255))
    else:
        for i, (rgb, _total, working) in enumerate(projects):
            dot(SIZE / 2 + (i - (len(projects) - 1) / 2) * 8, SIZE - 4, 2.6 + (0.8 * abs(math.sin(o.t * 2.4 + i)) if working else 0), rgb)
    if o.approval:  # something needs the owner
        dot(SIZE - 8, 8, 6.4 + 0.6 * math.sin(o.t * 5), AMBER)
        d.rounded_rectangle([v * SS for v in (SIZE - 8.9, 4.2, SIZE - 7.1, 8.8)], SS, fill=(*INK, 255))
        d.ellipse([v * SS for v in (SIZE - 9, 9.8, SIZE - 7, 11.8)], fill=(*INK, 255))
    img.alpha_composite(layer.resize((SIZE, SIZE), Image.LANCZOS))
    return img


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
