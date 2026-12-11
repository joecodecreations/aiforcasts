#!/usr/bin/env python3
"""Generate the brand images in web/static/img (run locally; outputs are committed).

    .venv/bin/python tools/make_images.py

favicon.svg, logo-512.png, og-default.png, og-predictions.png and one og-<category>.png
per category (1200x630, used as the social card when a story has no publisher image).
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline.common import categories, site_config  # noqa: E402

OUT = ROOT / "web/static/img"
SERIF_BOLD = "/System/Library/Fonts/Supplemental/Georgia Bold.ttf"
SANS_BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
SANS = "/System/Library/Fonts/Supplemental/Arial.ttf"
INK = (16, 19, 42)
ACCENT = (91, 91, 214)


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def mark(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fg, accent, bg_circle=None):
    """The radar/forecast glyph: two arcs and a rising needle."""
    if bg_circle:
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=bg_circle)
    w = max(2, int(r * 0.15))
    for scale, alpha in ((0.72, 255), (0.40, 150)):
        rr = r * scale
        oy = cy + r * 0.38
        col = fg if alpha == 255 else mix(bg_circle or (0, 0, 0), fg, 0.55) if bg_circle else fg
        draw.arc([cx - rr, oy - rr, cx + rr, oy + rr], 180, 360, fill=col, width=w)
    oy = cy + r * 0.38
    tip = (cx + r * 0.47, cy - r * 0.42)
    draw.line([(cx, oy), tip], fill=accent, width=int(w * 1.2))
    dr = r * 0.17
    draw.ellipse([tip[0] - dr, tip[1] - dr, tip[0] + dr, tip[1] + dr], fill=accent)


def gradient_bg(size, c1, c2, glow):
    w, h = size
    img = Image.new("RGB", size, c1)
    px = img.load()
    for y in range(h):
        for x in range(0, w):
            t = (x / w * 0.6 + y / h * 0.4)
            px[x, y] = mix(c1, c2, t)
    glow_layer = Image.new("RGB", size, (0, 0, 0))
    gd = ImageDraw.Draw(glow_layer)
    gd.ellipse([w * 0.55, -h * 0.5, w * 1.3, h * 0.8], fill=glow)
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(120))
    return Image.blend(img, Image.composite(glow_layer, img, glow_layer.convert("L")), 0.55)


def og(path: Path, kicker: str, headline: str, color):
    W, H = 1200, 630
    base = gradient_bg((W, H), INK, mix(INK, color, 0.45), color)
    d = ImageDraw.Draw(base)
    mark(d, 110, 112, 46, (255, 255, 255), color, bg_circle=mix(INK, color, 0.25))
    d.text((180, 84), "AI", font=ImageFont.truetype(SERIF_BOLD, 50), fill=(255, 255, 255))
    d.text((180 + 58, 84), "Forcasts", font=ImageFont.truetype(SERIF_BOLD, 50), fill=mix(color, (255, 255, 255), 0.55))
    d.rounded_rectangle([72, 250, 72 + 12, 250 + 12], 3, fill=color)
    d.text((96, 243), kicker.upper(), font=ImageFont.truetype(SANS_BOLD, 26), fill=mix(color, (255, 255, 255), 0.6))
    size = 64
    while True:
        font = ImageFont.truetype(SERIF_BOLD, size)
        words, lines, line = headline.split(), [], ""
        for wd in words:
            test = (line + " " + wd).strip()
            if d.textlength(test, font=font) > W - 160:
                lines.append(line)
                line = wd
            else:
                line = test
        lines.append(line)
        if len(lines) <= 3 or size <= 40:
            break
        size -= 4
    y = 300
    for ln in lines[:3]:
        d.text((72, y), ln, font=font, fill=(255, 255, 255))
        y += int(size * 1.22)
    d.text((72, H - 70), "aiforcasts.com  ·  AI news by field, summarized daily", font=ImageFont.truetype(SANS, 24),
           fill=(200, 203, 243))
    base.save(path, optimize=True)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    site = site_config()
    # favicon.svg
    (OUT / "favicon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="#10132a"/>'
        '<path d="M5.5 24a10.5 10.5 0 0 1 21 0" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round"/>'
        '<path d="M10.5 24a5.5 5.5 0 0 1 11 0" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" opacity=".55"/>'
        '<path d="M16 24 23.5 10" stroke="#8f8fff" stroke-width="2.8" stroke-linecap="round"/>'
        '<circle cx="23.5" cy="10" r="2.8" fill="#8f8fff"/></svg>\n', encoding="utf-8")
    # logo-512.png
    logo = Image.new("RGB", (512, 512), INK)
    d = ImageDraw.Draw(logo)
    mark(d, 256, 236, 200, (255, 255, 255), (143, 143, 255), bg_circle=(27, 31, 68))
    logo.save(OUT / "logo-512.png", optimize=True)
    og(OUT / "og-default.png", "AI news, by field", site["tagline"].split(" — ")[0], ACCENT)
    og(OUT / "og-predictions.png", "Predictions", "Where is AI going next? Dated, specific forecasts.", (143, 143, 255))
    og(OUT / "og-good.png", "Good AI", "AI news pointing toward a better future: cures, discoveries, abundance.", (15, 157, 118))
    og(OUT / "og-bad.png", "Bad AI", "AI news pointing toward a worse future: weapons, scams, surveillance, loss of control.", (214, 69, 61))
    og(OUT / "og-data.png", "By the numbers", "Good AI vs Bad AI: the split across 7 days to 5 years.", (91, 91, 214))
    og(OUT / "og-superintelligence.png", "Superintelligence watch", "How fast is AI growing? Compute, data and capability, charted.", (143, 143, 255))
    og(OUT / "og-consciousness.png", "A theory by Joey Sanchez", "Consciousness as an emergent and scalable property of intelligence", (92, 158, 214))
    for c in categories():
        og(OUT / f"og-{c['slug']}.png", c["name"], c["description"], hex_rgb(c["color"]))
    print("images written to", OUT)


if __name__ == "__main__":
    main()
