"""Turn recovered line timing into pictures: raster assembly, clamping,
luminance resampling and colour decoding."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np
from scipy.ndimage import median_filter, uniform_filter1d

from .frontend import Baseband, pick_decim
from .standards import Standard
from .sync import SyncResult

# Chroma band around the subcarrier: flat half-width and zero half-width, Hz.
CHROMA_FLAT = 0.6e6
CHROMA_ZERO = 1.2e6
# Luma notch around the subcarrier (narrower than the chroma band to keep detail).
NOTCH_FLAT = 0.45e6
NOTCH_ZERO = 1.0e6


@dataclass
class Picture:
    image: np.ndarray             # uint8 rows x cols x 3
    colour: bool
    rows_filled: float            # fraction of picture rows read from a real line
    coverage: float               # fraction of row pairs with at least one real line
    t_offset: float               # seconds from the start of the capture to the newest line used
    details: dict = field(default_factory=dict)


@dataclass
class Levels:
    """Signal levels of one capture (Hz, sign-corrected)."""
    amp: float                    # blank - sync tip
    blank: float                  # median blanking level
    burst: float                  # median burst phasor magnitude (0 when absent)
    burst_jitter: float           # rms burst phase error, rad
    colour_ok: bool


def _cubic(sig: np.ndarray, pos: np.ndarray) -> np.ndarray:
    """Catmull-Rom interpolation of `sig` at fractional positions `pos`."""
    i = np.floor(pos).astype(np.int64)
    f = (pos - i).astype(np.float32)
    np.clip(i, 1, len(sig) - 3, out=i)
    f2 = f * f
    f3 = f2 * f
    out = sig[i - 1] * (-0.5 * f3 + f2 - 0.5 * f)
    out += sig[i] * (1.5 * f3 - 2.5 * f2 + 1.0)
    out += sig[i + 1] * (-1.5 * f3 + 2.0 * f2 + 0.5 * f)
    out += sig[i + 2] * (0.5 * f3 - 0.5 * f2)
    return out


def _linear(sig: np.ndarray, pos: np.ndarray) -> np.ndarray:
    i = np.floor(pos).astype(np.int64)
    f = (pos - i).astype(np.float32)
    np.clip(i, 0, len(sig) - 2, out=i)
    return sig[i] * (1.0 - f) + sig[i + 1] * f


def _smooth_complex(z: np.ndarray, size: int) -> np.ndarray:
    return uniform_filter1d(z.real, size=size, mode="nearest") + 1j * uniform_filter1d(z.imag, size=size, mode="nearest")


def _fill_rows(img: np.ndarray, have: np.ndarray) -> None:
    """Fill rows where `have` is False from the nearest filled rows above and below."""
    if have.all() or not have.any():
        return
    good = np.flatnonzero(have)
    miss = np.flatnonzero(~have)
    k = np.searchsorted(good, miss)
    lo = good[np.clip(k - 1, 0, len(good) - 1)]
    hi = good[np.clip(k, 0, len(good) - 1)]
    lo = np.where(k == 0, hi, lo)
    hi = np.where(k == len(good), lo, hi)
    span = np.maximum(hi - lo, 1)
    w = ((miss - lo) / span).astype(np.float32)
    w = w.reshape((-1,) + (1,) * (img.ndim - 1))
    img[miss] = img[lo] * (1.0 - w) + img[hi] * w


class PictureBuilder:
    """Everything derived from one capture after sync recovery."""

    def __init__(self, bb: Baseband, sync: SyncResult, want_colour: bool = True,
                 amp_hint: Optional[float] = None, acc_hint: Optional[float] = None):
        self.bb = bb
        self.sync = sync
        std = self.std = sync.std
        fs = self.fs = bb.fs
        self.us = fs * 1e-6
        pol = np.float32(sync.polarity)
        t0h = self.t0h = sync.t0h
        n = bb.n
        nl = len(t0h)

        # ---- chroma band and colour burst --------------------------------- #
        self.dec_c = pick_decim(fs, 2.4e6)
        u, self.f_mix = bb.band(std.fsc, CHROMA_FLAT, CHROMA_ZERO, self.dec_c)
        self.u = u
        b0, b1 = std.burst_us
        kb = max(2, int((b1 - b0) * self.us / self.dec_c))
        i0 = np.rint((t0h + b0 * self.us) / self.dec_c).astype(np.int64)
        in_range = (i0 >= 0) & (i0 + kb < len(u))
        i0c = np.clip(i0, 0, max(len(u) - kb - 1, 0))
        burst = u[i0c[:, None] + np.arange(kb)[None, :]].mean(axis=1)
        burst[~in_range] = 0
        mag = np.abs(burst)
        active = in_range.copy()
        ref_mag = float(np.median(mag[active])) if active.any() else 0.0
        w = active & (mag > 0.4 * ref_mag) & (mag < 2.5 * ref_mag) if ref_mag > 0 else np.zeros(nl, bool)
        bw = np.where(w, burst, 0)

        if std.pal_switch:
            # Burst swings +/-45 degrees line by line about the -U axis.
            common = np.zeros(nl, dtype=np.complex128)
            common[1:-1] = 0.25 * (bw[:-2] + 2.0 * bw[1:-1] + bw[2:])
            common[0], common[-1] = common[1] if nl > 2 else bw[0], common[-2] if nl > 2 else bw[-1]
            ref = _smooth_complex(common, 5)
        else:
            ref = _smooth_complex(bw.astype(np.complex128), 5)
        rmag = np.abs(ref)
        overall = ref[rmag > 0].mean() if (rmag > 0).any() else 1.0 + 0j
        overall = overall / abs(overall) if abs(overall) > 0 else 1.0 + 0j
        ref_unit = np.where(rmag > 1e-9, ref / np.maximum(rmag, 1e-9), overall)
        self.ref_unit = ref_unit.astype(np.complex64)

        # Phase advance of the reference per line: subcarrier offset from f_mix.
        if w.sum() > 8:
            adv = np.sum(ref[1:] * np.conj(ref[:-1]))
            self.psi = float(np.angle(adv)) if abs(adv) > 0 else 0.0
        else:
            self.psi = 0.0

        rel = burst * np.conj(ref_unit)            # burst in the reference frame
        if std.pal_switch:
            line_no = np.arange(nl)
            alt = np.where(line_no & 1, -1.0, 1.0)
            sigma = np.sum(alt * rel.imag * w)
            sgn = alt * (1.0 if sigma >= 0 else -1.0)
            self.v_sign = sgn.astype(np.float32)
            # remove the +/-45 degree swing before measuring phase noise
            err = np.angle(rel * np.exp(-1j * np.pi / 4 * np.sign(rel.imag)))
            swing_ok = w.sum() > 8 and abs(sigma) > 0.3 * np.sum(np.abs(rel.imag) * w)
        else:
            self.v_sign = None
            err = np.angle(rel)
            swing_ok = True
        jitter = float(np.sqrt(np.mean(err[w] ** 2))) if w.sum() > 8 else np.pi

        # ---- luminance ---------------------------------------------------- #
        burst_present = ref_mag > 0.06 * max(sync.amp, 1e-9) and w.sum() > 0.5 * nl
        notch = (std.fsc, NOTCH_FLAT, NOTCH_ZERO) if burst_present else None
        y = bb.lowpass(std.luma_lp[0], std.luma_lp[1], notch=notch)
        if sync.polarity < 0:
            y = -y
        self.y = y

        # Clamp level per line: mean of the back porch. The burst sits there, but
        # the notch has removed it from the luma. Cameras differ in how early the
        # picture starts, so the window ends well before the nominal active start.
        tot = np.zeros(nl)
        cnt = np.zeros(nl)
        for a, b in std.clamp_us:
            width = max(int((b - a) * self.us), 2)
            j0 = np.rint(t0h + a * self.us).astype(np.int64)
            ok = (j0 >= 0) & (j0 + width <= n)
            j0c = np.clip(j0, 0, max(n - width, 0))
            win = y[j0c[:, None] + np.arange(width)[None, :]].sum(axis=1, dtype=np.float64)
            tot += np.where(ok, win, 0.0)
            cnt += np.where(ok, width, 0)
        have = cnt > 0
        blank = np.where(have, tot / np.maximum(cnt, 1), np.nan)
        if have.any():
            lines = np.arange(nl)
            blank = np.interp(lines, lines[have], blank[have])
            if nl >= 9:
                blank = uniform_filter1d(median_filter(blank, size=7, mode="nearest"), size=9, mode="nearest")
        else:
            blank = np.full(nl, sync.blank)
        blank_med = float(np.median(blank))
        self.distorted = False
        if abs(blank_med - sync.blank) > 0.25 * max(sync.amp, 1e-9):
            # The back porch does not agree with the level histogram: the burst has
            # been distorted into a level shift (severe multipath). Fall back to
            # the coarse estimate for every line, and do not trust the chroma.
            blank = np.full(nl, sync.blank)
            blank_med = float(sync.blank)
            self.distorted = True
        self.blank = blank
        amp = blank_med - sync.tip
        if not np.isfinite(amp) or amp <= 0:
            amp = sync.amp
        self.amp_measured = amp
        self.amp = amp if amp_hint is None else amp_hint

        acc_now = (0.25 * amp) / ref_mag if ref_mag > 0 else 1.0
        self.acc_measured = float(np.clip(acc_now, 0.4, 4.0))
        self.acc = self.acc_measured if acc_hint is None else acc_hint
        # Colour is shown only when the burst is clean and the channel is not
        # badly frequency-selective (which turns into hue errors that depend on
        # brightness and cannot be seen in the burst itself).
        colour_ok = bool(burst_present and swing_ok and jitter < 0.45
                         and not self.distorted and bb.envelope_cv < 0.45)
        self.levels = Levels(amp=amp, blank=blank_med, burst=ref_mag, burst_jitter=jitter, colour_ok=colour_ok)
        self.want_colour = want_colour

        # ---- which lines are usable, and their place in the raster -------- #
        t_end = (std.active_start_us + std.active_us) * self.us + 3
        self.line_ok = (t0h >= 2) & (t0h + t_end < n - 1)
        self._map_rows()

    # ------------------------------------------------------------------ #
    def _map_rows(self) -> None:
        sync, std = self.sync, self.std
        half = sync.half_idx
        nl = len(half)
        flen = sync.field_len or std.lines_per_frame
        if sync.vsync:
            vs = list(sync.vsync)
            while vs[0] > half[0]:
                vs.insert(0, vs[0] - flen)
            while vs[-1] + flen <= half[-1]:
                vs.append(vs[-1] + flen)
            vs = np.asarray(vs, dtype=np.int64)
            fidx = np.searchsorted(vs, half, side="right") - 1
            row = half - vs[np.clip(fidx, 0, len(vs) - 1)] - std.first_row_halflines
        else:
            # No vertical sync: show the lines in arrival order (the picture will roll).
            k = np.arange(nl)
            per_field = std.rows // 2
            fidx = k // per_field
            row = 2 * (k % per_field)
        self.field_idx = fidx
        self.row = row
        self.row_ok = self.line_ok & (row >= 0) & (row < std.rows) & (fidx >= 0)

    def groups(self) -> List[np.ndarray]:
        """Sets of line indices, one per output picture (oldest first)."""
        std = self.std
        idx = np.flatnonzero(self.row_ok)
        if len(idx) == 0:
            return []
        f = self.field_idx[idx]
        fields, counts = np.unique(f, return_counts=True)
        complete = fields[counts >= std.rows // 2 - 1]
        if len(complete) >= 4:
            out = []
            for k in range(0, len(complete) - 1, 2):
                pair = (complete[k], complete[k + 1])
                out.append(idx[(f == pair[0]) | (f == pair[1])])
            return out
        return [idx]

    def dark_level(self, lines: np.ndarray) -> float:
        """Darkest picture content above blanking, as a fraction of the
        blank-to-white span. Tells a source with a black-level pedestal
        (7.5 IRE "setup") from one whose black sits on the blanking level.
        Short runs of samples are averaged first so that noise does not pull
        the estimate down."""
        std = self.std
        sel = lines[:: max(1, len(lines) // 120)]
        x = (std.active_start_us + np.linspace(0.06, 0.94, 96) * std.active_us) * self.us
        idx = np.rint(self.t0h[sel][:, None] + x[None, :]).astype(np.int64)
        np.clip(idx, 0, len(self.y) - 1, out=idx)
        v = (self.y[idx] - self.blank[sel][:, None]) / (self.amp * std.white_over_sync)
        blocks = v.reshape(len(sel), 12, 8).mean(axis=2)
        return float(np.percentile(blocks, 2.0))

    # ------------------------------------------------------------------ #
    def render(self, lines: np.ndarray, deinterlace: str = "weave", setup: float = 0.0,
               saturation: float = 1.0) -> Optional[Picture]:
        std = self.std
        rows, cols = std.rows, std.cols
        src = np.full(rows, -1, dtype=np.int64)
        src[self.row[lines]] = lines                 # time order: the newest line wins
        if deinterlace == "field":
            newest = self.field_idx[lines].max()
            fields, counts = np.unique(self.field_idx[lines], return_counts=True)
            best = fields[np.argmax(counts + 0.001 * (fields == newest))]
            keep = np.zeros(rows, bool)
            sel = lines[self.field_idx[lines] == best]
            keep[self.row[sel]] = True
            src[~keep] = -1
        have = src >= 0
        if have.sum() < 16:
            return None
        rsel = np.flatnonzero(have)
        lsel = src[rsel]
        t0 = self.t0h[lsel]

        white = self.amp * std.white_over_sync
        scale = np.float32(1.0 / (white * (1.0 - setup)))

        # Luminance.
        x = (std.active_start_us + (np.arange(cols) + 0.5) / cols * std.active_us) * self.us
        pos = t0[:, None] + x[None, :]
        yv = _cubic(self.y, pos)
        yv -= (self.blank[lsel] + setup * white).astype(np.float32)[:, None]
        yv *= scale
        luma = np.empty((rows, cols), dtype=np.float32)
        luma[rsel] = yv
        _fill_rows(luma, have)
        if deinterlace == "blend":
            luma[1:-1] = 0.25 * luma[:-2] + 0.5 * luma[1:-1] + 0.25 * luma[2:]

        colour = bool(self.want_colour and self.levels.colour_ok)
        if colour:
            cc = cols // 4
            xc = (std.active_start_us + (np.arange(cc) + 0.5) / cc * std.active_us) * self.us
            posc = (t0[:, None] + xc[None, :]) / self.dec_c
            c = _linear(self.u, posc)
            # Rotate into the burst frame, undoing the drift since the burst.
            x_burst = 0.5 * (std.burst_us[0] + std.burst_us[1]) * self.us
            drift = np.exp(-1j * self.psi * (xc - x_burst) / self.sync.period).astype(np.complex64)
            c = c * np.conj(self.ref_unit[lsel])[:, None] * drift[None, :]
            gain = np.float32(2.0 * self.acc * saturation) * scale
            uu = np.empty((rows, cc), dtype=np.float32)
            vv = np.empty((rows, cc), dtype=np.float32)
            uu[rsel] = -c.real * gain
            if std.pal_switch:
                vv[rsel] = c.imag * gain * self.v_sign[lsel][:, None]
            else:
                vv[rsel] = -c.imag * gain
            _fill_rows(uu, have)
            _fill_rows(vv, have)
            # Average with the neighbouring lines of the same field: cancels
            # cross-colour (NTSC) and phase errors (PAL).
            for ch in (uu, vv):
                ch[2:-2] = 0.25 * ch[:-4] + 0.5 * ch[2:-2] + 0.25 * ch[4:]
            # Back to full width.
            xi = (np.arange(cols) + 0.5) / 4.0 - 0.5
            i0 = np.clip(np.floor(xi).astype(np.int64), 0, cc - 2)
            fr = np.clip(xi - i0, 0.0, 1.0).astype(np.float32)
            uf = uu[:, i0] * (1.0 - fr) + uu[:, i0 + 1] * fr
            vf = vv[:, i0] * (1.0 - fr) + vv[:, i0 + 1] * fr
            rgb = np.empty((rows, cols, 3), dtype=np.float32)
            rgb[..., 0] = luma + 1.140 * vf
            rgb[..., 1] = luma - 0.395 * uf - 0.581 * vf
            rgb[..., 2] = luma + 2.032 * uf
        else:
            rgb = np.repeat(luma[:, :, None], 3, axis=2)
        np.clip(rgb, 0.0, 1.0, out=rgb)
        img = (rgb * 255.0 + 0.5).astype(np.uint8)

        pairs = have.reshape(-1, 2).any(axis=1)
        newest_line = int(lsel.max())
        return Picture(image=img, colour=colour, rows_filled=float(have.mean()),
                       coverage=float(pairs.mean()),
                       t_offset=float((self.t0h[newest_line] + self.sync.period) / self.fs),
                       details={"p01": float(np.percentile(luma[::4, ::4], 1)),
                                "p99": float(np.percentile(luma[::4, ::4], 99))})
