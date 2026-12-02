"""Asherin quote cards — deterministic, Pillow-only.

Each quote is set on one of the Asherin Empire backgrounds (amber, emerald, gold),
picked at random per quote. Where the words go is computed, not hard-coded:

  • candidate anchors come from composition — the golden section (0.382·H), the
    optical centre (~0.43·H, where the eye settles, slightly above true centre) and
    the geometric centre;
  • nothing is ever drawn behind the words — no veil, panel or shadow. The type's
    colour is SAMPLED from the art: each word takes the hue of the pixels right
    behind it, and each line gets one shared lightness (light or dark, never
    flickering word to word) that clears the brightest / darkest streaks there —
    WCAG 3:1 for large text, 4.5:1 where the art allows it (the small @handle always
    aims for 4.5:1). The least-extreme passing shade wins, so the words look like
    part of the picture;
  • type size and vertical position are searched together (optical centre first,
    larger type first) for the spot where the art lets every line read cleanly;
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

import colorsys
from array import array

from PIL import Image, ImageDraw, ImageFilter, ImageFont

_ROOT = os.path.dirname(os.path.dirname(__file__))
_BG_DIR = os.path.join(_ROOT, "assets", "quote_backgrounds")
_FONT_DIR = os.path.join(_ROOT, "assets", "fonts")
_SERIF = os.path.join(_FONT_DIR, "InstrumentSerif-Italic.ttf")
_SANS = os.path.join(_FONT_DIR, "Outfit-Regular.ttf")
_SANS_BOLD = os.path.join(_FONT_DIR, "Outfit-Bold.ttf")

PHI = (1 + 5 ** 0.5) / 2
TARGET_CONTRAST = 4.5            # WCAG AA for normal (small) text — the @handle
LARGE_CONTRAST = 3.0             # WCAG AA for large text — the quote and the name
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
def _word_metrics(font, words: list[str]) -> tuple[list[float], float]:
    """Each word measured once (+ the space width). Segment widths are then sums —
    exact to within kerning across the space, which display type doesn't need."""
    return [font.getlength(w) for w in words], font.getlength(" ")


def _wrap(draw: ImageDraw.ImageDraw, words: list[str], font, max_w: int,
          metrics: tuple[list[float], float] | None = None) -> list[str]:
    ws, sp = metrics or _word_metrics(font, words)
    lines, cur, cur_w = [], [], 0.0
    for w, ww in zip(words, ws):
        trial = ww if not cur else cur_w + sp + ww
        if not cur or trial <= max_w:
            cur.append(w)
            cur_w = trial
        else:
            lines.append(" ".join(cur))
            cur, cur_w = [w], ww
    if cur:
        lines.append(" ".join(cur))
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
    metrics = _word_metrics(font, words)
    k = len(_wrap(draw, words, font, max_w, metrics))
    if k <= 1:
        return [" ".join(words)]
    n = len(words)
    ws, sp = metrics
    prefix = [0.0]
    for ww in ws:
        prefix.append(prefix[-1] + ww)
    width = lambda i, j: prefix[j] - prefix[i] + sp * (j - i - 1)  # noqa: E731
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
        return _wrap(draw, words, font, max_w, metrics)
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


def _layout(draw: ImageDraw.ImageDraw, text: str, W: int, H: int, scale: float = 1.0) -> _Layout:
    measure = int(W / PHI)                     # golden-ratio line measure
    avail_h = int(H * (SAFE_BOTTOM - SAFE_TOP) * 0.86 * scale)
    attrib_h = int(H * 0.085)
    for size in range(int(H * 0.088 * scale), int(H * 0.034), -2):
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
    word_inks: list[list[tuple[int, int, int]]]   # per line, one ink per word, sampled from the art
    name_ink: tuple[int, int, int]
    contrast: float                         # worst contrast actually achieved


def _word_boxes(W: int, lay: "_Layout", top: int) -> list[list[tuple[int, int, int, int]]]:
    """Where each word's glyphs sit, line by line (lines are centred)."""
    out = []
    space = lay.font.getlength(" ")
    for i, line in enumerate(lay.lines):
        x = (W - lay.font.getlength(line)) / 2
        y0 = top + i * lay.line_h
        row = []
        for word in line.split(" "):
            ww = lay.font.getlength(word)
            row.append((int(x), y0, int(x + max(ww, 1)) + 1, y0 + int(lay.font.size * 1.15)))
            x += ww + space
        out.append(row)
    return out


def _name_box(W: int, lay: "_Layout", top: int) -> tuple[int, int, int, int]:
    x0 = (W - lay.block_w) // 2
    attrib_top = top + lay.quote_h + int(lay.font.size * 0.9)
    return (x0 + lay.block_w // 4, attrib_top, x0 + 3 * lay.block_w // 4, top + lay.block_h)


@dataclass
class _Stats:
    bright: float                     # 95th-percentile luminance (what light ink must beat)
    dark: float                       # 5th-percentile luminance (what dark ink must beat)
    hue: float
    sat: float


_SAMPLE = 4          # colour sampling runs on a 1/4-size copy of the art (16x fewer pixels)


@lru_cache(maxsize=8)
def _small(name: str) -> Image.Image:
    bg = _background(name)
    return bg.resize((bg.width // _SAMPLE, bg.height // _SAMPLE), Image.BILINEAR)


def _stats(bg: Image.Image, box: tuple[int, int, int, int]) -> _Stats:
    """Luminance range + hue of the art under `box`. `bg` may be a theme name (fast,
    cached small copy) or an image (exact — used for the signature on the canvas)."""
    if isinstance(bg, str):
        x0, y0, x1, y1 = (v // _SAMPLE for v in box)
        return _stats_small(bg, (x0, y0, max(x1, x0 + 1), max(y1, y0 + 1)))
    crop = bg.crop(box).resize((64, 12), Image.BILINEAR)
    return _summarise(list(_pixels(crop)))


_LIN_LUT = None


def _lin_lut() -> list[float]:
    global _LIN_LUT
    if _LIN_LUT is None:
        _LIN_LUT = [_lin(v) for v in range(256)]
    return _LIN_LUT


@lru_cache(maxsize=8)
def _grid(name: str):
    """Per-wallpaper tables, built once: per-pixel luminance rows of the small copy, and
    summed-area tables of R, G, B so a region's mean colour is O(1)."""
    img = _small(name)
    w, h = img.size
    lut = _lin_lut()
    px = list(_pixels(img))
    # compact typed arrays (8 bytes a value) — plain lists of Python numbers cost ~5x
    zero = array("q", bytes(8 * (w + 1)))
    lum_rows, sat_r, sat_g, sat_b = [], [zero], [zero], [zero]
    for y in range(h):
        row = px[y * w:(y + 1) * w]
        lum_rows.append(array("d", (0.2126 * lut[r] + 0.7152 * lut[g] + 0.0722 * lut[b] for r, g, b in row)))
        for table, ch in ((sat_r, 0), (sat_g, 1), (sat_b, 2)):
            prev, acc, line = table[-1], 0, array("q", [0])
            for x in range(w):
                acc += row[x][ch]
                line.append(prev[x + 1] + acc)
            table.append(line)
    del px
    return w, h, lum_rows, sat_r, sat_g, sat_b


@lru_cache(maxsize=8192)
def _stats_small(name: str, box: tuple[int, int, int, int]) -> _Stats:
    w, h, lum_rows, sr, sg, sb = _grid(name)
    x0, y0, x1, y1 = max(0, box[0]), max(0, box[1]), min(w, box[2]), min(h, box[3])
    if x1 <= x0 or y1 <= y0:
        x0, y0, x1, y1 = 0, 0, 1, 1
    lums = sorted(v for row in lum_rows[y0:y1] for v in row[x0:x1])
    n = (x1 - x0) * (y1 - y0)

    def mean(t):
        return (t[y1][x1] - t[y0][x1] - t[y1][x0] + t[y0][x0]) / n / 255

    hue, _l, sat = colorsys.rgb_to_hls(mean(sr), mean(sg), mean(sb))
    return _Stats(_pct(lums, 0.95), _pct(lums, 0.05), hue, sat)


def _summarise(px: list) -> _Stats:
    lums = sorted(rel_lum(p) for p in px)
    n = len(px)
    r, g, b = (sum(p[i] for p in px) / n / 255 for i in range(3))
    hue, _l, sat = colorsys.rgb_to_hls(r, g, b)
    return _Stats(_pct(lums, 0.95), _pct(lums, 0.05), hue, sat)


def _worst_contrast(bg: Image.Image, boxes, ink) -> float:
    """Worst contrast of `ink` against the real pixels under each box (brightest
    streaks for light ink, darkest for dark ink)."""
    return min(_ink_contrast(_stats(bg, box), ink) for box in boxes)


def _ink_contrast(st: _Stats, ink) -> float:
    """Worst-case contrast against the pixels behind the text. An ink brighter than
    every streak is limited by the brightest; darker than every streak, by the
    darkest; anything in between matches some pixel exactly, so it has none."""
    li = rel_lum(ink)
    if li >= st.bright:
        return contrast(li, st.bright)
    if li <= st.dark:
        return contrast(li, st.dark)
    return 1.0


_LIGHT_STEPS = [x / 100 for x in range(51, 98)]      # mid → extreme (light)
_DARK_STEPS = [x / 100 for x in range(49, 2, -1)]     # mid → extreme (dark)


@lru_cache(maxsize=4096)
def _shade_table(hue_q: int, sat_q: int) -> dict[float, tuple[tuple[int, int, int], float]]:
    """lightness -> (rgb, relative luminance) for one quantised hue/saturation."""
    hue, sat = hue_q / 400, sat_q / 100
    out = {}
    for lightness in _LIGHT_STEPS + _DARK_STEPS:
        r, g, b = colorsys.hls_to_rgb(hue, lightness, sat)
        rgb = (round(r * 255), round(g * 255), round(b * 255))
        out[lightness] = (rgb, rel_lum(rgb))
    return out


def _table(st: _Stats):
    return _shade_table(round(st.hue * 400) % 400, round(max(0.18, min(0.5, st.sat * 0.9)) * 100))


def _shade(st: _Stats, lightness: float) -> tuple[int, int, int]:
    """The art's own hue (from the pixels behind the text) at a given lightness."""
    return _table(st)[round(lightness, 2)][0]


def _lum_contrast(st: _Stats, li: float) -> float:
    if li >= st.bright:
        return contrast(li, st.bright)
    if li <= st.dark:
        return contrast(li, st.dark)
    return 1.0


def _needed_lightness(st: _Stats, direction: str, target: float) -> float:
    """Least extreme lightness (most colour) in `direction` that reaches 4.5:1, else
    `target`, else the most legible (most extreme) lightness. Contrast only grows as
    the shade moves toward the extreme, so this is a binary search, not a scan."""
    steps = _LIGHT_STEPS if direction == "light" else _DARK_STEPS
    table = _table(st)
    for need in (max(target, TARGET_CONTRAST), target):
        if _lum_contrast(st, table[steps[-1]][1]) < need:
            continue                                  # even the extreme can't reach it
        lo, hi = 0, len(steps) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if _lum_contrast(st, table[steps[mid]][1]) >= need:
                hi = mid
            else:
                lo = mid + 1
        return steps[lo]
    return steps[-1]


def sample_ink(st: _Stats, target: float = LARGE_CONTRAST,
               direction: str | None = None) -> tuple[tuple[int, int, int], float]:
    """An ink in the art's own hue, as close to the art's tone as legibility allows.
    Returns (rgb, contrast). Never paints anything behind the text."""
    best = None
    for d in ((direction,) if direction else ("light", "dark")):
        ink = _shade(st, _needed_lightness(st, d, target))
        c = _ink_contrast(st, ink)
        key = (max(0.0, target - c), -min(c, TARGET_CONTRAST))
        if best is None or key < best[0]:
            best = (key, ink, c)
    assert best is not None
    return best[1], best[2]


def _line_inks(stats: list[_Stats]) -> tuple[list[tuple[int, int, int]], list[float]]:
    """One tone for the whole line — a single direction AND a single lightness (the
    one every word on the line needs), so nothing flickers word to word. Each word
    still takes its hue from the pixels right behind it."""
    best = None
    for direction in ("light", "dark"):
        needs = [_needed_lightness(st, direction, LARGE_CONTRAST) for st in stats]
        lightness = max(needs) if direction == "light" else min(needs)
        inks = [_shade(st, lightness) for st in stats]
        cs = [_ink_contrast(st, ink) for st, ink in zip(stats, inks)]
        key = (sum(max(0.0, LARGE_CONTRAST - c) for c in cs), -sum(min(c, TARGET_CONTRAST) for c in cs))
        if best is None or key < best[0]:
            best = (key, inks, cs)
    assert best is not None
    return best[1], best[2]


def _place(bg: Image.Image, theme: Theme, lay: _Layout) -> tuple[float, _Placement]:
    """Best vertical position for this layout. Returns (score, placement); lower is
    better — legibility shortfall dominates, then distance from the optical centre."""
    W, H = bg.size
    cache: dict[tuple[int, int, int, int], _Stats] = {}

    def stats(box):
        if box not in cache:
            cache[box] = _stats(theme.name, box)      # cached small copy of the art
        return cache[box]

    best: tuple[float, _Placement] | None = None
    lo = int(H * SAFE_TOP)
    hi = max(lo, int(H * SAFE_BOTTOM) - lay.block_h)
    for top in sorted({min(hi, max(lo, int(H * f / 100 - lay.block_h / 2))) for f in range(22, 66, 3)}):
        centre = (top + lay.block_h / 2) / H
        pref_pen = abs(centre - 0.43) * 0.6         # optical centre preferred
        rows, cs = [], []
        for row in _word_boxes(W, lay, top):
            inks, row_c = _line_inks([stats(b) for b in row])
            rows.append(inks)
            cs.extend(row_c)
        name_ink, name_c = sample_ink(stats(_name_box(W, lay, top)))
        cs.append(name_c)
        shortfall = sum(max(0.0, LARGE_CONTRAST - c) for c in cs)
        discomfort = sum(max(0.0, TARGET_CONTRAST - c) for c in cs) / len(cs)
        score = shortfall * 10 + discomfort * 0.15 + pref_pen
        if best is None or score < best[0]:
            best = (score, _Placement(top, rows, name_ink, min(cs)))
    assert best is not None
    return best


def compose(bg: Image.Image, theme: Theme, text: str) -> tuple[_Layout, _Placement]:
    """Pick type size + position. Largest type first; step down only if that lets the
    words sit where they read cleanly in the art's own colours (a mild penalty keeps
    the type big whenever it can be)."""
    W, H = bg.size
    draw = ImageDraw.Draw(bg.copy())
    best = None
    for scale in (1.0, 0.86, 0.74, 0.64, 0.56):
        cand = _layout(draw, text, W, H, scale)
        score, cand_place = _place(bg, theme, cand)
        score += (1.0 - scale) * 0.8
        if best is None or score < best[0]:
            best = (score, cand, cand_place)
        if score < 0.05:
            break
    assert best is not None
    return best[1], best[2]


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

    lay, place = compose(canvas, theme, text)
    draw = ImageDraw.Draw(canvas, "RGBA")

    # opening quote mark, hung in the accent colour just above the first line
    qm_font = _font(_SERIF, int(lay.font.size * 1.6))
    qm_w = draw.textlength("“", font=qm_font)
    draw.text(((W - qm_w) / 2, place.top - lay.font.size * 0.95), "“",
              font=qm_font, fill=theme.accent + (200,))

    # the quote, each balanced line centred
    y = place.top
    space = draw.textlength(" ", font=lay.font)
    for line, inks in zip(lay.lines, place.word_inks):
        x = (W - draw.textlength(line, font=lay.font)) / 2
        for word, ink in zip(line.split(" "), inks):
            draw.text((x, y), word, font=lay.font, fill=ink)
            x += draw.textlength(word, font=lay.font) + space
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
    # sample the signature's colour from exactly where it's written (not the avatar),
    # and keep the @handle in the same tone direction so the pair reads as one
    name_w = _tracked_len(draw, name_txt, name_font, tracking)
    nbox = (int(tx), int(ty), int(tx + name_w) + 1, int(ty + name_font.size * 1.15))
    hbox = (int(tx), int(ty + name_font.size * 1.25), int(tx + text_w) + 1,
            int(ty + name_font.size * 1.25 + handle_font.size * 1.3)) if handle_txt else nbox
    pair = [_stats(canvas, nbox), _stats(canvas, hbox)]
    # follow the quote's last line (light or dark) when that reads; flip only if it can't
    last = place.word_inks[-1][0] if place.word_inks and place.word_inks[-1] else (0, 0, 0)
    last_dir = "light" if colorsys.rgb_to_hls(*(c / 255 for c in last))[1] >= 0.5 else "dark"
    options = []
    for direction in (last_dir, "dark" if last_dir == "light" else "light"):
        n_ink, n_c = sample_ink(pair[0], TARGET_CONTRAST, direction)
        h_ink, h_c = sample_ink(pair[1], TARGET_CONTRAST, direction)
        shortfall = max(0.0, LARGE_CONTRAST - n_c) + max(0.0, TARGET_CONTRAST - h_c)
        options.append((shortfall, n_ink, h_ink))
    _short, name_ink, handle_ink = options[0] if options[0][0] == 0 else min(options, key=lambda o: o[0])
    _draw_tracked(draw, (tx, ty), name_txt, name_font, name_ink, tracking)
    if handle_txt:
        draw.text((tx, ty + name_font.size * 1.25), handle_txt, font=handle_font, fill=handle_ink)

    out = io.BytesIO()
    canvas.save(out, format="PNG", compress_level=6)
    return out.getvalue()
