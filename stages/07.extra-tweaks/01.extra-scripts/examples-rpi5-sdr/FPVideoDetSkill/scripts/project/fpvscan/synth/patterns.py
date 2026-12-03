"""Built-in test pictures.

All pictures are RGB uint8 at the square-pixel size of the active picture
(640x480 for NTSC, 768x576 for PAL), so a circle drawn here is a circle on a
4:3 screen. Row 0 is the top line; even rows belong to the first field.
"""
from __future__ import annotations

import math
from functools import lru_cache
from typing import Callable, Tuple, Union

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ACTIVE_SIZE = {"NTSC": (640, 480), "PAL": (768, 576)}
ACTIVE_US = {"NTSC": 52.66, "PAL": 52.0}        # active line duration, for the multiburst
PATTERNS = ("bars", "geometry", "animated", "grey", "black", "white")
ANIMATED_PATTERNS = ("animated",)

_BARS_75 = [(191, 191, 191), (191, 191, 0), (0, 191, 191), (0, 191, 0),
            (191, 0, 191), (191, 0, 0), (0, 0, 191)]


@lru_cache(maxsize=16)
def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                      # very old Pillow: fixed-size bitmap font
        return ImageFont.load_default()


def _size(standard: str) -> Tuple[int, int]:
    return ACTIVE_SIZE[standard.upper()]


# --------------------------------------------------------------------------- #
def colour_bars(standard: str = "NTSC") -> np.ndarray:
    """75 % colour bars with a reverse-bar strip and a white/black/grey-step foot."""
    w, h = _size(standard)
    img = np.zeros((h, w, 3), np.uint8)
    h1, h2 = int(h * 0.67), int(h * 0.75)
    edges = [round(i * w / 7) for i in range(8)]
    reverse = [(0, 0, 191), (0, 0, 0), (191, 0, 191), (0, 0, 0), (0, 191, 191), (0, 0, 0), (191, 191, 191)]
    for i in range(7):
        img[:h1, edges[i]:edges[i + 1]] = _BARS_75[i]
        img[h1:h2, edges[i]:edges[i + 1]] = reverse[i]
    # foot: -I, 100 % white, +Q, black, then a five-step grey scale
    foot = [(0, 58, 98), (255, 255, 255), (59, 0, 126), (0, 0, 0)]
    x_foot = [round(i * w * 5 / 28) for i in range(5)]
    for i, col in enumerate(foot):
        img[h2:, x_foot[i]:x_foot[i + 1]] = col
    x0 = x_foot[-1]
    steps = 5
    for i in range(steps):
        xa = x0 + round(i * (w - x0) / steps)
        xb = x0 + round((i + 1) * (w - x0) / steps)
        img[h2:, xa:xb] = round(255 * i / (steps - 1))
    return img


# --------------------------------------------------------------------------- #
@lru_cache(maxsize=4)
def _geometry_base(standard: str) -> np.ndarray:
    standard = standard.upper()
    w, h = _size(standard)
    c = h / 12.0                                    # grid cell, square: 16 x 12 cells
    im = Image.new("RGB", (w, h), (36, 36, 44))
    d = ImageDraw.Draw(im)

    # grid
    for i in range(1, 16):
        x = round(i * c)
        d.line([(x, 0), (x, h - 1)], fill=(150, 150, 150), width=2)
    for j in range(1, 12):
        y = round(j * c)
        d.line([(0, y), (w - 1, y)], fill=(150, 150, 150), width=2)

    # panel that carries the text and patches, so they sit on a plain background
    d.rectangle([round(2 * c) + 2, round(1 * c) + 2, round(14 * c) - 1, round(11 * c) - 1], fill=(24, 24, 28))

    # large circle and centre cross: aspect ratio and centring
    cx, cy, r = w / 2.0, h / 2.0, 5.4 * c
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255), width=3)
    # corner circles
    rc = 0.9 * c
    for (gx, gy) in ((1.0, 1.0), (15.0, 1.0), (1.0, 11.0), (15.0, 11.0)):
        d.ellipse([gx * c - rc, gy * c - rc, gx * c + rc, gy * c + rc], outline=(255, 255, 255), width=2)

    # picture edge: a 2-pixel white frame exactly on the border, plus coloured corner wedges
    d.rectangle([0, 0, w - 1, h - 1], outline=(255, 255, 255), width=2)
    t = round(1.0 * c)
    wedges = {"TL": ((0, 0), (t, 0), (0, t), (220, 40, 40)),
              "TR": ((w - 1, 0), (w - 1 - t, 0), (w - 1, t), (40, 200, 40)),
              "BL": ((0, h - 1), (t, h - 1), (0, h - 1 - t), (60, 60, 230)),
              "BR": ((w - 1, h - 1), (w - 1 - t, h - 1), (w - 1, h - 1 - t), (220, 220, 40))}
    f_small = _font(max(10, round(0.42 * c)))
    for name, (p0, p1, p2, col) in wedges.items():
        d.polygon([p0, p1, p2], fill=col)
    d.text((round(1.05 * c), round(0.12 * c)), "TL", fill=(255, 255, 255), font=f_small)
    d.text((round(14.3 * c), round(0.12 * c)), "TR", fill=(255, 255, 255), font=f_small)
    d.text((round(1.05 * c), round(11.4 * c)), "BL", fill=(255, 255, 255), font=f_small)
    d.text((round(14.3 * c), round(11.4 * c)), "BR", fill=(255, 255, 255), font=f_small)

    # headline text
    f_big = _font(round(0.95 * c))
    f_mid = _font(round(0.6 * c))
    title = "NTSC 525/59.94" if standard == "NTSC" else "PAL 625/50"
    tw = d.textlength(title, font=f_big)
    d.text(((w - tw) / 2, round(1.15 * c)), title, fill=(255, 255, 255), font=f_big)
    sub = "FPVSCAN SYNTH"
    tw = d.textlength(sub, font=f_mid)
    d.text(((w - tw) / 2, round(2.35 * c)), sub, fill=(255, 220, 60), font=f_mid)

    # colour patches (100 % white, 75 % colours, black)
    patches = [(255, 255, 255)] + _BARS_75[1:] + [(0, 0, 0)]
    x0, x1 = 3.0 * c, 13.0 * c
    y0, y1 = round(4.55 * c), round(5.75 * c)
    for i, col in enumerate(patches):
        xa = round(x0 + i * (x1 - x0) / len(patches))
        xb = round(x0 + (i + 1) * (x1 - x0) / len(patches))
        d.rectangle([xa, y0, xb - 1, y1], fill=col)

    # grey staircase
    y0, y1 = round(5.9 * c), round(6.6 * c)
    nst = 10
    for i in range(nst):
        xa = round(x0 + i * (x1 - x0) / nst)
        xb = round(x0 + (i + 1) * (x1 - x0) / nst)
        g = round(255 * i / (nst - 1))
        d.rectangle([xa, y0, xb - 1, y1], fill=(g, g, g))

    arr = np.array(im)

    # multiburst: 0.5, 1, 2, 3, 4 MHz gratings (horizontal resolution check)
    px_rate = w / (ACTIVE_US[standard] * 1e-6)
    y0, y1 = round(6.75 * c), round(7.65 * c)
    freqs = (0.5e6, 1e6, 2e6, 3e6, 4e6)
    for i, f in enumerate(freqs):
        xa = round(x0 + i * (x1 - x0) / len(freqs)) + 2
        xb = round(x0 + (i + 1) * (x1 - x0) / len(freqs)) - 2
        x = np.arange(xb - xa)
        g = np.round(127.5 + 95.0 * np.cos(2 * np.pi * f / px_rate * x)).astype(np.uint8)
        arr[y0:y1, xa:xb, :] = g[None, :, None]

    # field identification: F1 box lights only first-field rows, F2 only second-field rows
    y0, y1 = round(7.85 * c), round(8.85 * c)
    xa, xb = round(3.0 * c), round(4.6 * c)
    arr[y0:y1, xa:xb] = 0
    arr[y0:y1:2, xa:xb] = 255 if y0 % 2 == 0 else 0
    arr[y0 + 1:y1:2, xa:xb] = 0 if y0 % 2 == 0 else 255
    xa2, xb2 = round(5.4 * c), round(7.0 * c)
    arr[y0:y1, xa2:xb2] = 0
    arr[y0:y1:2, xa2:xb2] = 0 if y0 % 2 == 0 else 255
    arr[y0 + 1:y1:2, xa2:xb2] = 255 if y0 % 2 == 0 else 0

    im = Image.fromarray(arr)
    d = ImageDraw.Draw(im)
    d.text((round(2.15 * c), round(8.0 * c)), "F1", fill=(255, 255, 255), font=f_mid)
    d.text((round(4.7 * c), round(8.0 * c)), "F2", fill=(255, 255, 255), font=f_mid)
    # thin diagonals: a swapped field order or torn lines show as combs
    for k in range(6):
        xs = round((7.6 + 0.9 * k) * c)
        d.line([(xs, y0), (xs + round(1.6 * c), y1)], fill=(255, 255, 255), width=1)
    return np.array(im)


def geometry(standard: str = "NTSC", frame: Union[int, None] = None) -> np.ndarray:
    """Grid, circles, corner markers, patches and text. With `frame` given the
    picture also carries a frame counter and moving elements."""
    standard = standard.upper()
    base = _geometry_base(standard)
    w, h = _size(standard)
    c = h / 12.0
    im = Image.fromarray(base.copy())
    d = ImageDraw.Draw(im)
    f_cnt = _font(round(0.8 * c))
    label = "STATIC PATTERN" if frame is None else f"FRAME {int(frame) % 1000000:06d}"
    tw = d.textlength(label, font=f_cnt)
    d.text(((w - tw) / 2, round(3.25 * c)), label, fill=(120, 255, 120), font=f_cnt)
    if frame is not None:
        fr = int(frame)
        # ball bouncing left-right along the track near the bottom
        period = 100
        ph = (fr % period) / period
        tri = 2 * ph if ph < 0.5 else 2 - 2 * ph
        bx = (2.6 + 10.8 * tri) * c
        by = 9.95 * c
        rb = 0.55 * c
        d.rectangle([round(2.0 * c) + 3, round(9.2 * c), round(14.0 * c) - 3, round(10.7 * c)], outline=(90, 90, 90), width=1)
        d.ellipse([bx - rb, by - rb, bx + rb, by + rb], fill=(255, 220, 0), outline=(255, 255, 255), width=2)
        # small clock, one turn per 60 frames
        ccx, ccy, cr = 15.0 * c, 6.0 * c, 0.85 * c
        d.ellipse([ccx - cr, ccy - cr, ccx + cr, ccy + cr], fill=(0, 0, 0), outline=(255, 255, 255), width=2)
        ang = 2 * math.pi * (fr % 60) / 60.0
        d.line([(ccx, ccy), (ccx + 0.8 * cr * math.sin(ang), ccy - 0.8 * cr * math.cos(ang))], fill=(255, 60, 60), width=3)
        # fast block in the top strip: 8 pixels per frame
        xs = (fr * 8) % (w - round(c))
        d.rectangle([xs, round(0.2 * c), xs + round(c), round(0.75 * c)], fill=(255, 255, 255))
    return np.array(im)


# --------------------------------------------------------------------------- #
def pattern_image(name: str, standard: str = "NTSC", frame: int = 0) -> np.ndarray:
    """RGB uint8 picture of a built-in pattern. `frame` matters only for animated patterns."""
    name = name.lower()
    w, h = _size(standard)
    if name == "bars":
        return colour_bars(standard)
    if name == "geometry":
        return geometry(standard, None)
    if name == "animated":
        return geometry(standard, frame)
    if name in ("grey", "gray"):
        return np.full((h, w, 3), 128, np.uint8)
    if name == "black":
        return np.zeros((h, w, 3), np.uint8)
    if name == "white":
        return np.full((h, w, 3), 255, np.uint8)
    raise ValueError(f"unknown pattern {name!r}; choose from {PATTERNS}")


def fit_image(img, standard: str = "NTSC", fit: str = "stretch") -> np.ndarray:
    """Resample any picture (array, PIL image or file path) to the active size."""
    w, h = _size(standard)
    if isinstance(img, str):
        img = Image.open(img)
    if isinstance(img, np.ndarray):
        a = img
        if a.dtype != np.uint8:
            a = np.clip(a * (255.0 if a.max() <= 1.0 else 1.0), 0, 255).astype(np.uint8)
        if a.ndim == 2:
            a = np.repeat(a[:, :, None], 3, axis=2)
        img = Image.fromarray(a[:, :, :3])
    img = img.convert("RGB")
    if img.size == (w, h):
        return np.array(img)
    if fit == "letterbox":
        scale = min(w / img.width, h / img.height)
        nw, nh = max(1, round(img.width * scale)), max(1, round(img.height * scale))
        canvas = Image.new("RGB", (w, h), (0, 0, 0))
        canvas.paste(img.resize((nw, nh), Image.LANCZOS), ((w - nw) // 2, (h - nh) // 2))
        return np.array(canvas)
    return np.array(img.resize((w, h), Image.LANCZOS))


def make_source(source, standard: str = "NTSC", fit: str = "stretch") -> Tuple[Callable[[int], np.ndarray], Callable[[int], object]]:
    """Normalise a picture source to (image_of_frame, cache_key_of_frame).

    `source` may be a pattern name, an image (array, PIL image, file path) or
    a callable `f(frame_index) -> image`.
    """
    if isinstance(source, str) and source.lower() in PATTERNS + ("gray",):
        name = source.lower()
        if name in ANIMATED_PATTERNS:
            return (lambda fr: pattern_image(name, standard, fr)), (lambda fr: fr)
        img = pattern_image(name, standard)
        return (lambda fr: img), (lambda fr: 0)
    if callable(source):
        return (lambda fr: fit_image(source(fr), standard, fit)), (lambda fr: fr)
    img = fit_image(source, standard, fit)
    return (lambda fr: img), (lambda fr: 0)
