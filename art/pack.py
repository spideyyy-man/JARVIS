"""Rendered frames -> what the app plays: one strip per clip (frames side by side, WebP) and Spideyy's face as an icon.

    python art/pack.py <frames dir>
"""
import math
import random
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

SRC, OUT = Path(sys.argv[1]), Path(__file__).resolve().parents[1] / "backend" / "jarvis" / "assets" / "spideyy"
CELL = 224
INK = (8, 8, 26)  # a thin dark edge, so the suit reads on any desktop

clips: dict[str, list[Path]] = {}
for f in sorted(SRC.glob("*_*.png")):
    clips.setdefault(f.stem.rsplit("_", 1)[0], []).append(f)


def edged(path: Path) -> Image.Image:
    im = Image.open(path).convert("RGBA")
    a = im.getchannel("A")
    ring = a.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(0.8))
    under = Image.new("RGBA", im.size, (*INK, 0))
    under.putalpha(ImageChops.lighter(ring, a))
    under.alpha_composite(im)
    return under


def warp(t: float, size: int) -> Image.Image:
    """Space rushing past behind him (hover): streaks that shoot out of the middle and rings that open. t = 0..1, loops."""
    rng, big, mid = random.Random(5), size * 2, size
    im = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for r in range(mid, 0, -4):  # a deep blue well that fades out before the edge, so there is no disc
        d.ellipse((mid - r, mid - r, mid + r, mid + r), fill=(14, 22, 84, round(225 * min(1.0, 1.7 * (1 - r / mid)))))
    for k in range(3):
        p = (t + k / 3) % 1
        r = mid * (0.15 + 0.80 * p ** 1.5)
        layer = Image.new("RGBA", im.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).ellipse((mid - r, mid - r, mid + r, mid + r), outline=(74, 124, 255, round(255 * math.sin(p * math.pi))), width=round(8 + 20 * p))
        im.alpha_composite(layer)
    for k in range(34):
        a, p = (k + rng.random() * 0.8) / 34 * math.tau, (rng.random() + t * rng.choice((1, 2))) % 1
        color = rng.choice(((116, 168, 255), (226, 26, 38), (70, 112, 255), (150, 208, 255)))
        r0, r1, w = mid * (0.22 + 0.62 * p ** 1.4), mid * (0.30 + 0.70 * p ** 1.1), 5 + 24 * p
        x, y, nx, ny = math.cos(a), math.sin(a), -math.sin(a) * w / 2, math.cos(a) * w / 2
        d.polygon([(mid + x * r0, mid + y * r0), (mid + x * r1 + nx, mid + y * r1 + ny), (mid + x * r1 - nx, mid + y * r1 - ny)], fill=(*color, round(255 * math.sin(p * math.pi) ** 0.6)))
    return im.resize((size, size), Image.LANCZOS)


OUT.mkdir(parents=True, exist_ok=True)
for name, files in clips.items():
    strip = Image.new("RGBA", (CELL * len(files), CELL), (0, 0, 0, 0))
    for i, f in enumerate(files):
        cell = edged(f)
        if name == "hover":
            back = warp(i / len(files), cell.width)
            back.alpha_composite(cell)
            cell = back
        strip.paste(cell.resize((CELL, CELL), Image.LANCZOS), (i * CELL, 0))
    strip.save(OUT / f"{name}.webp", quality=84, method=3)
    print(name, len(files), (OUT / f"{name}.webp").stat().st_size // 1024, "KB")
edged(clips["face"][0]).resize((192, 192), Image.LANCZOS).save(OUT / "face.png", optimize=True)  # the tray and tab icon
