"""Asherin quote cards — deterministic, Pillow-only.

Each quote is set on one of the Asherin Empire backgrounds (amber, emerald, gold),
picked at random per quote. Where the words go is computed, not hard-coded:

  • candidate anchors come from composition — the golden section (0.382·H), the
    optical centre (~0.43·H, where the eye settles, slightly above true centre) and
    the geometric centre;
  • for each anchor, light and dark theme ink are tested against the brightest /
    darkest streaks under the block (WCAG relative luminance), targeting a 4.5:1
    contrast ratio;
  • if the background can't reach that on its own, a soft feathered scrim is added
    behind the words — and the anchor needing the least scrim wins (ties go to the
    optical centre), so the art stays as untouched as possible;
  • lines are balanced (every line close to the same width) within a golden-ratio
    measure (W/φ), with typographic line-height and gaps so nothing crowds.

Type: Instrument Serif Italic for the quote, the same serif for the author's name (a signature), Outfit (a geometric sans matching
the backgrounds' "asherin empire" lettering) for the @handle. The author's avatar
sits in a small rounded-square tile (no border) beside their name.
"""
from __future__ import annotations

import io
import os
import random
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont

_ROOT = os.path.dirname(os.path.dirname(__file__))
_BG_DIR = os.path.join(_ROOT, "assets", "quote_backgrounds")
_FONT_DIR = os.path.join(_ROOT, "assets", "fonts")
_SERIF = os.path.join(_FONT_DIR, "InstrumentSerif-Italic.ttf")
_SANS = os.path.join(_FONT_DIR, "Outfit-Regular.ttf")
_SANS_BOLD = os.path.join(_FONT_DIR, "Outfit-Bold.ttf")

PHI = (1 + 5 ** 0.5) / 2
TARGET_CONTRAST = 4.5            # WCAG AA for normal text
SAFE_TOP, SAFE_BOTTOM = 0.08, 0.83   # keep clear of the corner mark + the logo/hashtag footer


@dataclass(frozen=True)
class Theme:
    name: str
    title: str                        # what people pick in /quote theme:
    light_ink: tuple[int, int, int]   # used on dark ground
    dark_ink: tuple[int, int, int]    # used on light ground
    accent: tuple[int, int, int]      # quote mark, handle tint


THEMES = {
    "amber":   Theme("amber",   "amber haze",   (248, 238, 224), (38, 24, 12), (214, 162, 98)),
    "emerald": Theme("emerald", "emerald veil", (236, 246, 228), (12, 34, 16), (150, 204, 128)),
    "gold":    Theme("gold",    "golden hour",  (255, 236, 196), (28, 19, 6),  (232, 184, 92)),
}


# ── colour science ────────────────────────────────────────────────────────────
def _lin(c: float) -> float:
    c /= 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def rel_lum(rgb: tuple[int, int, int]) -> float:
    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast(l1: float, l2: float) -> float:
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _region_lums(bg: Image.Image, box: tuple[int, int, int, int]) -> list[float]:
    """Relative luminance of a downsampled region (fast, enough for percentiles)."""
    crop = bg.crop(box).resize((48, 24), Image.BILINEAR)
    return sorted(rel_lum(px) for px in _pixels(crop))


def _pixels(img: Image.Image):
    """Pixel iterator that works before and after Pillow 14 removes getdata()."""
    flat = getattr(img, "get_flattened_data", None)
    return flat() if flat else img.getdata()


def _pct(vals: list[float], p: float) -> float:
    return vals[min(len(vals) - 1, max(0, int(p * (len(vals) - 1))))]


# ── assets ────────────────────────────────────────────────────────────────────
def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(path, size)
    except Exception:  # noqa: BLE001 — never crash a render over a font
        return ImageFont.load_default(size=size)


@lru_cache(maxsize=8)
def _background(name: str) -> Image.Image:
    """Load a background and remove the stray corner number baked into the art."""
    im = Image.open(os.path.join(_BG_DIR, f"{name}.webp")).convert("RGB")
    W, H = im.size
    # The top-right corner carries a deck page number on a smooth gradient. A wide
    # median filter erases thin digit strokes while keeping the local tone, then a
    # blur and a feathered mask blend it back in seamlessly.
    x0, y0, x1, y1 = int(W * 0.915), 0, W, int(H * 0.13)
    m = 40
    region = im.crop((x0 - m, y0, x1, y1 + m))
    clean = region.filter(ImageFilter.MedianFilter(31)).filter(ImageFilter.GaussianBlur(10))
    mask = Image.new("L", region.size, 0)
    ImageDraw.Draw(mask).rectangle((m, 0, region.width, region.height - m), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(14))
    im.paste(clean, (x0 - m, y0), mask)
    return im


def backgrounds() -> list[str]:
    return [n for n in THEMES if os.path.exists(os.path.join(_BG_DIR, f"{n}.webp"))]


# ── text layout ───────────────────────────────────────────────────────────────
def _wrap(draw: ImageDraw.ImageDraw, words: list[str], font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if not cur or draw.textlength(trial, font=font) <= max_w:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


_WEAK = {"a", "an", "the", "of", "to", "in", "on", "at", "for", "and", "or", "but",
         "by", "with", "as", "is", "my", "your", "our", "their", "his", "her", "its"}


def _balanced(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    """Optimal line breaking for display type: keep the greedy line count at max_w,
    then choose breaks that (1) even out line widths, (2) prefer breaking after
    punctuation, (3) never end a line on a weak word (the/a/of/to…), and (4) avoid a
    lone last word — so phrases read as units instead of jumping together."""
    words = text.split()
    if not words:
        return [""]
    k = len(_wrap(draw, words, font, max_w))
    if k <= 1:
        return [" ".join(words)]
    n = len(words)
    width = lambda i, j: draw.textlength(" ".join(words[i:j]), font=font)  # noqa: E731
    total = width(0, n)
    target = total / k
    big = (max_w * 0.30) ** 2
    INF = float("inf")
    # best[j][l] = min cost to set words[:j] in l lines
    best = [[INF] * (k + 1) for _ in range(n + 1)]
    back = [[-1] * (k + 1) for _ in range(n + 1)]
    best[0][0] = 0.0
    for l in range(1, k + 1):
        for j in range(1, n + 1):
            for i in range(l - 1, j):
                if best[i][l - 1] == INF:
                    continue
                w = width(i, j)
                if w > max_w:
                    continue
                c = (target - w) ** 2
                last = words[j - 1]
                is_last_line = (j == n)
                if not is_last_line:
                    if last.lower().strip(",.;:!?\"'") in _WEAK:
                        c += big
                    if last[-1:] in ",.;:!?\u2014":
                        c -= (max_w * 0.18) ** 2
                elif j - i == 1 and n > 1:
                    c += big * 0.6           # lone last word
                cost = best[i][l - 1] + c
                if cost < best[j][l]:
                    best[j][l], back[j][l] = cost, i
    if best[n][k] == INF:
        return _wrap(draw, words, font, max_w)
    lines, j = [], n
    for l in range(k, 0, -1):
        i = back[j][l]
        lines.append(" ".join(words[i:j]))
        j = i
    return lines[::-1]


@dataclass
class _Layout:
    font: ImageFont.FreeTypeFont
    lines: list[str]
    line_h: int
    block_w: int
    block_h: int
    quote_h: int


def _layout(draw: ImageDraw.ImageDraw, text: str, W: int, H: int) -> _Layout:
    measure = int(W / PHI)                     # golden-ratio line measure
    avail_h = int(H * (SAFE_BOTTOM - SAFE_TOP) * 0.86)
    attrib_h = int(H * 0.085)
    for size in range(int(H * 0.088), int(H * 0.034), -2):
        font = _font(_SERIF, size)
        lines = _balanced(draw, text, font, measure)
        line_h = int(size * 1.32)
        quote_h = line_h * len(lines)
        gap = int(size * 0.9)
        block_h = quote_h + gap + attrib_h
        if block_h <= avail_h and len(lines) <= 6:
            block_w = max(int(draw.textlength(l, font=font)) for l in lines)
            return _Layout(font, lines, line_h, block_w, block_h, quote_h)
    size = int(H * 0.034)
    font = _font(_SERIF, size)
    lines = _balanced(draw, text, font, measure)
    line_h = int(size * 1.32)
    block_w = max(int(draw.textlength(l, font=font)) for l in lines)
    return _Layout(font, lines, line_h, block_w,
                   line_h * len(lines) + int(size * 0.9) + attrib_h, line_h * len(lines))


@dataclass
class _Placement:
    top: int
    ink: tuple[int, int, int]
    scrim: float          # 0..1 veil strength actually needed (measured)
    scrim_dark: bool      # darken (light ink) vs lighten (dark ink)


def _regions(W: int, lay: "_Layout", top: int) -> list[tuple[int, int, int, int]]:
    """The two areas whose legibility matters: the quote lines and the name strip."""
    x0 = (W - lay.block_w) // 2
    attrib_top = top + lay.quote_h + int(lay.font.size * 0.9)
    return [(x0, top, x0 + lay.block_w, top + lay.quote_h),
            (x0, attrib_top, x0 + lay.block_w, top + lay.block_h)]


def _worst_contrast(bg: Image.Image, boxes, ink, veil_rgb, s: float) -> float:
    """Composite a veil of strength s onto the real pixels under each box and return
    the worst contrast of `ink` against them (brightest streaks for light ink,
    darkest for dark ink)."""
    li = rel_lum(ink)
    light_ink = li > 0.5
    worst = float("inf")
    for box in boxes:
        crop = bg.crop(box).resize((64, 20), Image.BILINEAR)
        if s > 0:
            crop = Image.blend(crop, Image.new("RGB", crop.size, veil_rgb), s)
        lums = sorted(rel_lum(px) for px in _pixels(crop))
        ref = _pct(lums, 0.95) if light_ink else _pct(lums, 0.05)
        worst = min(worst, contrast(li, ref))
    return worst


def _needed_scrim(bg, boxes, ink, veil_rgb) -> float:
    if _worst_contrast(bg, boxes, ink, veil_rgb, 0.0) >= TARGET_CONTRAST:
        return 0.0
    lo, hi = 0.0, 0.92
    if _worst_contrast(bg, boxes, ink, veil_rgb, hi) < TARGET_CONTRAST:
        return 1.0                     # unreachable — scored out
    for _ in range(14):
        mid = (lo + hi) / 2
        if _worst_contrast(bg, boxes, ink, veil_rgb, mid) >= TARGET_CONTRAST:
            hi = mid
        else:
            lo = mid
    return hi


def _place(bg: Image.Image, theme: Theme, lay: _Layout) -> _Placement:
    W, H = bg.size
    # anchor -> preference penalty: optical centre preferred, golden section and
    # geometric centre close behind, the lower golden section as a fallback
    anchors = {0.43: 0.0, 1 / PHI ** 2: 0.06, 0.5: 0.08, 1 - 1 / PHI ** 2: 0.16}
    best: tuple[float, _Placement] | None = None
    for frac, pref_pen in anchors.items():
        top = int(H * frac - lay.block_h / 2)
        top = max(int(H * SAFE_TOP), min(top, int(H * SAFE_BOTTOM) - lay.block_h))
        boxes = _regions(W, lay, top)
        for ink, dark_veil in ((theme.light_ink, True), (theme.dark_ink, False)):
            veil = (0, 0, 0) if dark_veil else (255, 255, 255)
            s = _needed_scrim(bg, boxes, ink, veil)
            score = s + pref_pen
            if best is None or score < best[0]:
                best = (score, _Placement(top, ink, s, dark_veil))
    assert best is not None
    return best[1]


def _scrim(canvas: Image.Image, box: tuple[int, int, int, int], strength: float, dark: bool) -> None:
    """Soft rounded veil behind the text. The blur radius is kept well inside the
    padding so the veil is at full measured strength under every glyph and only
    feathers out in the margin."""
    if strength <= 0.005:
        return
    W, H = canvas.size
    x0, y0, x1, y1 = box
    pad = int(min(W, H) * 0.11)
    sigma = pad / 2.6
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle((x0 - pad, y0 - pad, x1 + pad, y1 + pad),
                                           radius=pad * 2, fill=int(255 * min(strength, 0.92)))
    mask = mask.filter(ImageFilter.GaussianBlur(sigma))
    veil = Image.new("RGB", (W, H), (0, 0, 0) if dark else (255, 255, 255))
    canvas.paste(veil, (0, 0), mask)


def _draw_tracked(draw: ImageDraw.ImageDraw, xy, text: str, font, fill, tracking: float) -> None:
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += draw.textlength(ch, font=font) + tracking


def _tracked_len(draw: ImageDraw.ImageDraw, text: str, font, tracking: float) -> float:
    return sum(draw.textlength(ch, font=font) for ch in text) + tracking * max(0, len(text) - 1)


def _avatar_tile(avatar_bytes: bytes | None, d: int) -> Image.Image | None:
    """The author's avatar as a rounded square (corner radius ~24% of the side), no border."""
    if not avatar_bytes:
        return None
    try:
        av = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
    except Exception:  # noqa: BLE001
        return None
    s = min(av.size)
    av = av.crop(((av.width - s) // 2, (av.height - s) // 2,
                  (av.width + s) // 2, (av.height + s) // 2))
    ss = d * 4                                  # supersample for smooth corners
    av = av.resize((ss, ss), Image.LANCZOS)
    m = Image.new("L", (ss, ss), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, ss - 1, ss - 1), radius=int(ss * 0.24), fill=255)
    tile = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    tile.paste(av, (0, 0), m)
    return tile.resize((d, d), Image.LANCZOS)


# ── public API ────────────────────────────────────────────────────────────────
def render_quote(avatar_bytes: bytes | None, text: str, name: str, handle: str = "",
                 footer: str = "", background: str | None = None,
                 seed: int | None = None) -> bytes:
    """Render a quote card and return PNG bytes. `background` forces one of
    amber/emerald/gold; otherwise one is chosen at random (seeded if given)."""
    text = " ".join((text or "").split()) or "…"
    choices = backgrounds()
    if not choices:
        raise FileNotFoundError("no quote backgrounds found in assets/quote_backgrounds")
    bg_name = background if background in choices else random.Random(seed).choice(choices)
    theme = THEMES[bg_name]
    canvas = _background(bg_name).copy()
    W, H = canvas.size
    draw = ImageDraw.Draw(canvas)

    lay = _layout(draw, text, W, H)
    place = _place(canvas, theme, lay)
    block_x = (W - lay.block_w) // 2
    _scrim(canvas, (block_x, place.top, block_x + lay.block_w, place.top + lay.block_h),
           place.scrim, place.scrim_dark)
    draw = ImageDraw.Draw(canvas, "RGBA")

    # opening quote mark, hung in the accent colour just above the first line
    qm_font = _font(_SERIF, int(lay.font.size * 1.6))
    qm_w = draw.textlength("“", font=qm_font)
    draw.text(((W - qm_w) / 2, place.top - lay.font.size * 0.95), "“",
              font=qm_font, fill=theme.accent + (200,))

    # the quote, each balanced line centred
    y = place.top
    for line in lay.lines:
        lw = draw.textlength(line, font=lay.font)
        draw.text(((W - lw) / 2, y), line, font=lay.font, fill=place.ink)
        y += lay.line_h

    # attribution: avatar tile + "~ name" over "@handle", centred as one group
    y = place.top + lay.quote_h + int(lay.font.size * 0.9)
    # the name is set like a signature: the same italic serif as the quote, a touch larger
    name_font = _font(_SERIF, max(30, int(H * 0.046)))
    handle_font = _font(_SANS, max(17, int(H * 0.022)))
    tracking = name_font.size * 0.01
    name_txt = f"~ {name}".strip()
    handle_txt = (handle if handle.startswith("@") else f"@{handle}") if handle else ""
    text_w = max(_tracked_len(draw, name_txt, name_font, tracking),
                 draw.textlength(handle_txt, font=handle_font) if handle_txt else 0)
    d = int(H * 0.072)
    disc = _avatar_tile(avatar_bytes, d)
    gap = int(d * 0.32) if disc else 0
    group_w = (d + gap if disc else 0) + text_w
    gx = (W - group_w) / 2
    if disc:
        canvas.paste(disc, (int(gx), int(y)), disc)
    tx = gx + (d + gap if disc else 0)
    text_block_h = name_font.size + (int(handle_font.size * 1.35) if handle_txt else 0)
    ty = y + ((d - text_block_h) / 2 if disc else 0)
    _draw_tracked(draw, (tx, ty), name_txt, name_font, place.ink, tracking)
    if handle_txt:
        muted = tuple(int(c * 0.8 + a * 0.2) for c, a in zip(place.ink, theme.accent))
        hbox = (int(tx), int(ty + name_font.size * 1.25), int(tx + text_w),
                int(ty + name_font.size * 1.25 + handle_font.size * 1.3))
        if _worst_contrast(canvas, [hbox], muted, (0, 0, 0), 0.0) < TARGET_CONTRAST:
            muted = place.ink
        draw.text((tx, ty + name_font.size * 1.25), handle_txt, font=handle_font, fill=muted)

    out = io.BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    return out.getvalue()
