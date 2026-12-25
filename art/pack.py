"""Rendered frames -> what the app plays: one strip per clip (frames side by side, WebP) and Spideyy's face as an icon.

    python art/pack.py <frames dir>
"""
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter

SRC, OUT = Path(sys.argv[1]), Path(__file__).resolve().parents[1] / "backend" / "jarvis" / "assets" / "spideyy"
CELL = 224
INK = (46, 6, 12)  # a thin dark edge, so the white suit reads on a white desktop too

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


OUT.mkdir(parents=True, exist_ok=True)
for name, files in clips.items():
    strip = Image.new("RGBA", (CELL * len(files), CELL), (0, 0, 0, 0))
    for i, f in enumerate(files):
        strip.paste(edged(f).resize((CELL, CELL), Image.LANCZOS), (i * CELL, 0))
    strip.save(OUT / f"{name}.webp", quality=84, method=6)
    print(name, len(files), (OUT / f"{name}.webp").stat().st_size // 1024, "KB")
first = edged(clips["idle"][0])  # lenses open, looking ahead: the head alone
s = first.width
face = first.crop((int(s * 0.23), int(s * 0.155), int(s * 0.77), int(s * 0.695)))
face.resize((192, 192), Image.LANCZOS).save(OUT / "face.png", optimize=True)
