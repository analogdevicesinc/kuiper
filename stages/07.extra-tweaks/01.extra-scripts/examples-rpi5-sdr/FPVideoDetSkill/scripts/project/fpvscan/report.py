"""Text, JSON and PNG reports of a scan (used by the headless mode)."""
from __future__ import annotations

import json
import time
from typing import List, Optional, Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .plotstyle import BAND_ALPHA, KIND_NAMES, LINE_WIDTH, THEMES, hex_to_rgb
from .types import KIND_ANALOG, KIND_DIGITAL, KIND_OTHER, Detection, Spectrum


# --------------------------------------------------------------------------- #
# text / json
# --------------------------------------------------------------------------- #
def detections_table(detections: Sequence[Detection]) -> str:
    if not detections:
        return "No signals detected."
    rows = [("#", "MHz", "chan", "BW MHz", "SNR dB", "duty", "class", "conf")]
    for i, d in enumerate(detections, start=1):
        rows.append((str(i), f"{d.fc / 1e6:.1f}", d.channel or "-", f"{d.bw / 1e6:.1f}",
                     f"{d.snr_db:.0f}", f"{d.duty_cycle:.2f}", d.label or d.kind, f"{d.confidence:.2f}"))
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]))]
    lines = []
    for k, r in enumerate(rows):
        lines.append("  ".join(cell.ljust(w) if c in (2, 6) else cell.rjust(w)
                               for c, (cell, w) in enumerate(zip(r, widths))))
        if k == 0:
            lines.append("  ".join("-" * w for w in widths))
    return "\n".join(lines)


def detections_json(detections: Sequence[Detection], **meta) -> dict:
    out = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **meta,
           "detections": [d.to_json() for d in detections]}
    return out


def write_json(path: str, obj: dict) -> None:
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=2)
        fh.write("\n")


# --------------------------------------------------------------------------- #
# spectrum picture
# --------------------------------------------------------------------------- #
def _font(size: int, bold: bool = False):
    names = ["DejaVuSans-Bold.ttf", "DejaVuSans.ttf"] if bold else ["DejaVuSans.ttf"]
    for name in names:
        for prefix in ("", "/usr/share/fonts/truetype/dejavu/"):
            try:
                return ImageFont.truetype(prefix + name, size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def split_segments(freqs: np.ndarray, gap_factor: float = 20.0):
    """Index ranges of the contiguous stretches of a stitched sweep (the
    default sweep covers three separate bands)."""
    if len(freqs) < 2:
        return [(0, len(freqs))]
    df = np.diff(freqs)
    step = float(np.median(df))
    cuts = np.nonzero(df > gap_factor * step)[0] + 1
    edges = [0, *cuts.tolist(), len(freqs)]
    return [(a, b) for a, b in zip(edges[:-1], edges[1:]) if b - a > 1]


def _nice_step(span: float, target: int) -> float:
    raw = span / max(target, 1)
    mag = 10 ** np.floor(np.log10(raw))
    for m in (1, 2, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def _envelope(x: np.ndarray, y: np.ndarray, x0: float, x1: float, px: int):
    """Reduce a dense trace to one (min, max) pair per pixel column."""
    col = np.clip(((x - x0) / (x1 - x0) * (px - 1)).astype(int), 0, px - 1)
    lo = np.full(px, np.inf)
    hi = np.full(px, -np.inf)
    np.minimum.at(lo, col, y)
    np.maximum.at(hi, col, y)
    ok = np.isfinite(lo)
    return np.nonzero(ok)[0], lo[ok], hi[ok]


def render_spectrum_png(spectrum: Spectrum, detections: Sequence[Detection], path: Optional[str] = None,
                        theme: str = "light", width: int = 1500, height: int = 560,
                        title: str = "Sweep") -> Image.Image:
    """Draw the stitched sweep, one panel per contiguous band on a shared power
    axis, with each detection marked by a wash over its bandwidth and a label."""
    th = THEMES[theme]
    S = 2  # supersample for smooth lines
    W, H = width * S, height * S
    img = Image.new("RGB", (W, H), th["surface"])
    over = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    od = ImageDraw.Draw(over)
    f_title, f_axis, f_lab = _font(17 * S, True), _font(12 * S), _font(12 * S)

    freqs = np.asarray(spectrum.freqs, dtype=float)
    psd = np.asarray(spectrum.psd_db, dtype=float)
    psd_max = None if spectrum.psd_max_db is None else np.asarray(spectrum.psd_max_db, dtype=float)
    segs = split_segments(freqs)

    left, right, top, bottom = 64 * S, 20 * S, 86 * S, 54 * S
    gap = 26 * S
    plot_w = W - left - right - gap * (len(segs) - 1)
    spans = np.array([freqs[b - 1] - freqs[a] for a, b in segs])
    # Proportional widths, but never squeeze a narrow band below a readable size.
    widths = np.maximum(spans / spans.sum(), 0.16)
    widths = (widths / widths.sum() * plot_w).astype(int)

    finite = psd[np.isfinite(psd)]
    ref = psd_max[np.isfinite(psd_max)] if psd_max is not None else finite
    y_lo = float(np.floor((np.percentile(finite, 1) - 4) / 10) * 10)
    y_hi = float(np.ceil((max(ref.max(), finite.max()) + 12) / 10) * 10)
    y0, y1 = top, H - bottom

    def ypix(v):
        return y1 - (np.clip(v, y_lo, y_hi) - y_lo) / (y_hi - y_lo) * (y1 - y0)

    # title, subtitle
    dr.text((left, 14 * S), title, font=f_title, fill=th["text"])
    n_an = sum(d.kind == KIND_ANALOG for d in detections)
    sub = f"{len(detections)} signal{'s' if len(detections) != 1 else ''} detected, {n_an} analog video"
    dr.text((left, 40 * S), sub, font=f_axis, fill=th["text2"])

    # legend (top right): line keys and class swatches, text in text ink
    kinds_present = [k for k in (KIND_ANALOG, KIND_DIGITAL, KIND_OTHER) if any(d.kind == k for d in detections)]
    items = [("line", th["trace"], "Mean power")]
    if psd_max is not None:
        items.append(("line", th["trace2"], "Max hold"))
    items += [("swatch", th[k], KIND_NAMES[k]) for k in kinds_present]
    x = W - right
    for kind, colour, text in reversed(items):
        tw = dr.textlength(text, font=f_axis)
        x -= tw
        dr.text((x, 40 * S), text, font=f_axis, fill=th["text2"])
        x -= 8 * S
        if kind == "line":
            dr.line([(x - 18 * S, 47 * S), (x, 47 * S)], fill=colour, width=LINE_WIDTH * S)
            x -= 18 * S
        else:
            dr.rounded_rectangle([x - 12 * S, 41 * S, x, 53 * S], radius=3 * S, fill=colour)
            x -= 12 * S
        x -= 18 * S

    # y grid and labels (shared axis, labelled once on the left)
    ystep = _nice_step(y_hi - y_lo, 6)
    yv = np.arange(np.ceil(y_lo / ystep) * ystep, y_hi + 1e-9, ystep)
    x_cursor = left
    panels = []
    for (a, b), w in zip(segs, widths):
        panels.append((a, b, x_cursor, x_cursor + w))
        x_cursor += w + gap
    for v in yv:
        yy = ypix(v)
        for (_, _, px0, px1) in panels:
            dr.line([(px0, yy), (px1, yy)], fill=th["grid"], width=S)
        txt = f"{v:.0f}"
        dr.text((left - 8 * S - dr.textlength(txt, font=f_axis), yy - 7 * S), txt, font=f_axis, fill=th["text2"])
    dr.text((10 * S, top - 24 * S), "dB", font=f_axis, fill=th["text2"])

    label_boxes: List[tuple] = []
    for (a, b, px0, px1) in panels:
        f0, f1 = freqs[a], freqs[b - 1]
        # x ticks
        fstep = _nice_step((f1 - f0) / 1e6, max(int((px1 - px0) / (90 * S)), 2))
        ticks = np.arange(np.ceil(f0 / 1e6 / fstep) * fstep, f1 / 1e6 + 1e-9, fstep)
        for t in ticks:
            xx = px0 + (t * 1e6 - f0) / (f1 - f0) * (px1 - px0)
            dr.line([(xx, y0), (xx, y1)], fill=th["grid"], width=S)
            txt = f"{t:.0f}"
            dr.text((xx - dr.textlength(txt, font=f_axis) / 2, y1 + 8 * S), txt, font=f_axis, fill=th["text2"])
        dr.line([(px0, y1), (px1, y1)], fill=th["axis"], width=S)

        # detection washes (under the trace)
        for d in detections:
            if not (f0 <= d.fc <= f1):
                continue
            xa = px0 + (max(d.fc - d.bw / 2, f0) - f0) / (f1 - f0) * (px1 - px0)
            xb = px0 + (min(d.fc + d.bw / 2, f1) - f0) / (f1 - f0) * (px1 - px0)
            xb = max(xb, xa + 3 * S)
            rgb = hex_to_rgb(th[d.kind])
            od.rectangle([xa, y0, xb, y1], fill=(*rgb, int(255 * BAND_ALPHA)))

    img = Image.alpha_composite(img.convert("RGBA"), over).convert("RGB")
    dr = ImageDraw.Draw(img)

    for (a, b, px0, px1) in panels:
        f0, f1 = freqs[a], freqs[b - 1]
        npx = max(int((px1 - px0) / S), 2)
        if psd_max is not None:
            cols, _, hi = _envelope(freqs[a:b], psd_max[a:b], f0, f1, npx)
            pts = [(px0 + c * S, float(ypix(v))) for c, v in zip(cols, hi)]
            if len(pts) > 1:
                dr.line(pts, fill=th["trace2"], width=S, joint="curve")
        cols, lo, hi = _envelope(freqs[a:b], psd[a:b], f0, f1, npx)
        pts = [(px0 + c * S, float(ypix(v))) for c, v in zip(cols, hi)]
        if len(pts) > 1:
            dr.line(pts, fill=th["trace"], width=LINE_WIDTH * S, joint="curve")

        # direct labels for video feeds only
        ordered = sorted([d for d in detections if f0 <= d.fc <= f1],
                         key=lambda d: (d.kind != KIND_ANALOG, -d.snr_db))
        for d in ordered:
            xc = px0 + (d.fc - f0) / (f1 - f0) * (px1 - px0)
            sel = (freqs[a:b] >= d.fc - d.bw / 2) & (freqs[a:b] <= d.fc + d.bw / 2)
            top_trace = psd_max if psd_max is not None else psd
            peak = float(np.nanmax(top_trace[a:b][sel])) if sel.any() else y_lo
            name = d.channel or f"{d.fc / 1e6:.0f}"
            if d.kind == KIND_ANALOG:
                text = f"{name}  {d.fc / 1e6:.0f} MHz  {d.standard or ''}".rstrip()
            elif d.kind == KIND_DIGITAL:
                text = f"{d.fc / 1e6:.0f} MHz  digital"
            else:
                continue   # label selectively: other signals keep their wash; the table and JSON list them
            tw = dr.textlength(text, font=f_lab)
            bw_box = tw + 16 * S
            bx0 = min(max(xc - bw_box / 2, px0), px1 - bw_box)
            by0 = max(float(ypix(peak)) - 24 * S, y0 - 22 * S)
            box = (bx0, by0, bx0 + bw_box, by0 + 16 * S)
            if any(not (box[2] < o[0] or box[0] > o[2] or box[3] < o[1] or box[1] > o[3]) for o in label_boxes):
                if d.kind == KIND_ANALOG:
                    box = (box[0], box[1] - 18 * S, box[2], box[3] - 18 * S)
                else:
                    continue   # the table and JSON still carry it
            label_boxes.append(box)
            dot_r = 4 * S
            cy = (box[1] + box[3]) / 2
            dr.ellipse([box[0], cy - dot_r, box[0] + 2 * dot_r, cy + dot_r], fill=th[d.kind],
                       outline=th["surface"], width=S)
            dr.text((box[0] + 2 * dot_r + 6 * S, box[1]), text, font=f_lab, fill=th["text"])

    # axis title
    xt = "Frequency (MHz)"
    dr.text(((left + W - right) / 2 - dr.textlength(xt, font=f_axis) / 2, H - 22 * S), xt, font=f_axis, fill=th["text2"])

    img = img.resize((width, height), Image.LANCZOS)
    if path:
        img.save(path)
    return img
