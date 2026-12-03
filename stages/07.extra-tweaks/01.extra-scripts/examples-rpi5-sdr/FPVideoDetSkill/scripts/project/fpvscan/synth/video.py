"""Composite video (CVBS) encoding for NTSC-M and PAL-B/G/I.

Written from the published standards (SMPTE 170M, ITU-R BT.470/BT.1700), not
from any decoder. Signal values are in IRE-like units: blanking is 0, peak
white is 100, sync tip is -40 (NTSC) or -43 (PAL).

How it works: each video frame is pre-rendered into a line-locked table
(`cols` samples per line: sync, blanking and luminance in one table, the
chrominance envelope V + jU and the burst in a second, coarser one). Rendering
at an arbitrary sample rate, start time and clock error is then a linear
interpolation into those tables plus the colour subcarrier, which is generated
exactly from absolute time. Sync edges are raised-cosine shaped and are
evaluated analytically, so their position is not quantised to any sample grid.

Simplifications, stated once here:
* Every active line is a full line: the half lines at the top and bottom of
  the picture (NTSC 263/283, PAL 23) are blanked or drawn in full. PAL line
  623 is a half line as in the standard.
* PAL burst blanking (the Bruch sequence) is not reproduced; the burst is
  simply absent on the vertical-interval lines.
* Chrominance is encoded equiband on the U/V axes (no I/Q bandwidth split).
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional, Tuple

import numpy as np
import scipy.fft as sfft

from .patterns import ACTIVE_SIZE, make_source

_LUT_BITS = 16
_LUT_N = 1 << _LUT_BITS
_k = np.arange(_LUT_N, dtype=np.float64) / _LUT_N
LUT_POS = np.exp(2j * np.pi * _k).astype(np.complex64)      # exp(+j 2 pi x), x in cycles
LUT_NEG = np.conj(LUT_POS)                                   # exp(-j 2 pi x)
del _k


@dataclass(frozen=True)
class VideoStandard:
    name: str
    lines: int                 # lines per frame
    fh: float                  # line rate, Hz
    fsc: float                 # colour subcarrier, Hz
    sync_ire: float            # sync tip level (negative)
    setup_ire: float           # black level above blanking
    burst_ire: float           # burst peak amplitude
    t_sync: float              # horizontal sync width, s
    t_eq: float                # equalising pulse width, s
    t_serration: float         # gap between broad pulses, s
    t_active_start: float      # 0H to start of active picture, s
    t_active_end: float        # 0H to end of active picture, s
    t_burst_start: float       # 0H to start of burst, s
    burst_cycles: float
    first_line_f1: int         # first active line of field 1 (1-based frame line number)
    first_line_f2: int         # first active line of field 2
    luma_bw: float             # nominal luminance bandwidth, Hz
    pal: bool = False
    white_ire: float = 100.0

    @property
    def line_period(self) -> float:
        return 1.0 / self.fh

    @property
    def frame_rate(self) -> float:
        return self.fh / self.lines

    @property
    def field_rate(self) -> float:
        return 2.0 * self.fh / self.lines

    @property
    def frame_period(self) -> float:
        return self.lines / self.fh

    @property
    def span_ire(self) -> float:
        """Sync tip to peak white."""
        return self.white_ire - self.sync_ire

    @property
    def active_size(self) -> Tuple[int, int]:
        """(width, height) of the picture in square pixels."""
        return ACTIVE_SIZE[self.name]

    @property
    def lines_per_field(self) -> int:
        return self.active_size[1] // 2


NTSC = VideoStandard(
    name="NTSC", lines=525, fh=4.5e6 / 286.0, fsc=315.0e6 / 88.0,
    sync_ire=-40.0, setup_ire=7.5, burst_ire=20.0,
    t_sync=4.7e-6, t_eq=2.3e-6, t_serration=4.7e-6,
    t_active_start=9.4e-6, t_active_end=62.06e-6,
    t_burst_start=19.0 / (315.0e6 / 88.0), burst_cycles=9.0,
    first_line_f1=23, first_line_f2=286, luma_bw=4.2e6)

PAL = VideoStandard(
    name="PAL", lines=625, fh=15625.0, fsc=4433618.75,
    sync_ire=-43.0, setup_ire=0.0, burst_ire=150.0 / 7.0,
    t_sync=4.7e-6, t_eq=2.35e-6, t_serration=4.7e-6,
    t_active_start=10.5e-6, t_active_end=62.5e-6,
    t_burst_start=5.6e-6, burst_cycles=10.0,
    first_line_f1=23, first_line_f2=336, luma_bw=5.0e6, pal=True)

STANDARDS = {"NTSC": NTSC, "PAL": PAL}


def get_standard(standard) -> VideoStandard:
    if isinstance(standard, VideoStandard):
        return standard
    try:
        return STANDARDS[str(standard).upper()]
    except KeyError:
        raise ValueError(f"unknown video standard {standard!r}") from None


def active_geometry(standard) -> dict:
    """Where the picture sits in the frame, for anything that wants to compare
    a decoded picture with `reference_picture`."""
    s = get_standard(standard)
    w, h = s.active_size
    return {
        "standard": s.name, "lines": s.lines, "line_rate_hz": s.fh, "frame_rate_hz": s.frame_rate,
        "subcarrier_hz": s.fsc, "width": w, "height": h,
        "first_line_field1": s.first_line_f1, "first_line_field2": s.first_line_f2,
        "lines_per_field": s.lines_per_field,
        "active_start_s": s.t_active_start, "active_end_s": s.t_active_end,
        "top_row_is_field": 1,                      # picture row 0 is the first active line of field 1
        "sync_ire": s.sync_ire, "setup_ire": s.setup_ire, "burst_ire": s.burst_ire,
        "burst_start_s": s.t_burst_start, "burst_cycles": s.burst_cycles,
    }


# --------------------------------------------------------------------------- #
# Sync structure
# --------------------------------------------------------------------------- #
def half_line_pulses(standard) -> np.ndarray:
    """Width in seconds of the sync pulse that starts each half line of a frame
    (0 where no pulse starts). Index 0 is the first half of line 1."""
    s = get_standard(standard)
    n = 2 * s.lines
    w = np.zeros(n)
    broad = 0.5 * s.line_period - s.t_serration

    def normal(first_line, last_line):                  # 1-based, inclusive
        for ln in range(first_line, last_line + 1):
            w[2 * (ln - 1)] = s.t_sync

    if not s.pal:
        # field 1: lines 1-3 equalising, 4-6 vertical sync, 7-9 equalising
        w[0:6] = s.t_eq
        w[6:12] = broad
        w[12:18] = s.t_eq
        normal(10, 263)
        # field 2 starts half a line later: line 263 second half ... line 272 first half
        w[525:531] = s.t_eq
        w[531:537] = broad
        w[537:543] = s.t_eq
        normal(273, 525)
    else:
        # field 1: 5 broad pulses (lines 1-3a), 5 equalising (3b-5)
        w[0:5] = broad
        w[5:10] = s.t_eq
        normal(6, 310)
        # field 2: 5 equalising (311-313a), 5 broad (313b-315), 5 equalising (316-318a)
        w[620:625] = s.t_eq
        w[625:630] = broad
        w[630:635] = s.t_eq
        normal(319, 623)
        # 5 equalising pulses before field 1 of the next frame (623b-625)
        w[1245:1250] = s.t_eq
    return w


def burst_lines(standard) -> np.ndarray:
    """0-based indices of the lines that carry a colour burst."""
    s = get_standard(standard)
    if not s.pal:
        return np.r_[np.arange(10, 264), np.arange(273, 526)] - 1
    return np.r_[np.arange(7, 311), np.arange(320, 623)] - 1


def _smooth(v: np.ndarray) -> np.ndarray:
    """Raised-cosine step: 0 below -0.5, 1 above +0.5."""
    return 0.5 - 0.5 * np.cos(np.pi * np.clip(v + 0.5, 0.0, 1.0))


def _pulse(x: np.ndarray, width, rise: float) -> np.ndarray:
    """Unit pulse starting at x=0 with the given width; `rise` is the full edge duration."""
    return _smooth(x / rise) * _smooth((width - x) / rise)


@lru_cache(maxsize=8)
def _templates(name: str, cols: int, ccols: int, edge: float):
    """Frame-long tables holding everything that does not depend on the picture."""
    s = STANDARDS[name]
    L, H = s.lines, s.line_period
    w = half_line_pulses(s)
    u = np.arange(L * cols, dtype=np.float64) / cols             # position in lines
    hl = np.floor(2.0 * u).astype(np.int64)
    xh = (2.0 * u - hl) * (0.5 * H)                              # time into the half line
    wn = np.r_[w[1:], w[0]]
    sync = np.where(w[hl] > 0, _pulse(xh, np.maximum(w[hl], 1e-9), edge), 0.0)
    # leading half of the next pulse's edge reaches back into this half line
    sync += np.where(wn[hl] > 0, _pulse(xh - 0.5 * H, np.maximum(wn[hl], 1e-9), edge), 0.0)
    ys = (s.sync_ire * np.clip(sync, 0.0, 1.0)).astype(np.float32)

    x = (np.arange(cols, dtype=np.float64) / cols) * H           # time since 0H
    act = _pulse(x - s.t_active_start, s.t_active_end - s.t_active_start, edge).astype(np.float32)
    xc = (np.arange(ccols, dtype=np.float64) / ccols) * H
    actc = _pulse(xc - s.t_active_start, s.t_active_end - s.t_active_start, 2.0 * edge).astype(np.float32)
    gate = _pulse(xc - s.t_burst_start, s.burst_cycles / s.fsc, 0.35e-6).astype(np.float32)
    # PAL line 623 is a half line: its picture ends before the mid-line equalising pulse
    half = _pulse(x - s.t_active_start, 0.5 * H - 1.5e-6 - s.t_active_start, edge).astype(np.float32)
    halfc = _pulse(xc - s.t_active_start, 0.5 * H - 1.5e-6 - s.t_active_start, 2.0 * edge).astype(np.float32)
    return ys, act, actc, gate, half, halfc


# --------------------------------------------------------------------------- #
# Encoder
# --------------------------------------------------------------------------- #
class CompositeEncoder:
    """Turns a picture source into a composite video waveform.

    source      pattern name, image (array / PIL / path), or callable(frame) -> image
    colour      False gives a monochrome signal with no burst
    luma_bw     luminance bandwidth in Hz (default: the standard's nominal value)
    chroma_bw   -3 dB bandwidth of U and V in Hz
    chroma_gain scales burst and chrominance together (1.0 = standard levels;
                the real test transmitter measured about 1.25)
    edge        full duration of sync and blanking edges in seconds
    """

    def __init__(self, standard="NTSC", source="bars", colour: bool = True,
                 luma_bw: Optional[float] = None, chroma_bw: float = 1.3e6,
                 cols: int = 2048, edge: float = 0.25e-6, fit: str = "stretch",
                 cache_frames: int = 6, chroma_gain: float = 1.0):
        self.standard = get_standard(standard)
        self.colour = bool(colour)
        self.luma_bw = float(luma_bw or self.standard.luma_bw)
        self.chroma_bw = float(chroma_bw)
        self.chroma_gain = float(chroma_gain)
        self.cols = int(cols)
        self.ccols = max(256, self.cols // 4)
        self.edge = float(edge)
        self._image_of, self._key_of = make_source(source, self.standard.name, fit)
        self._cache: "OrderedDict[object, tuple]" = OrderedDict()
        self._cache_frames = int(cache_frames)
        self._base = {}
        self._prep()

    # -- public -------------------------------------------------------------- #
    def reference_picture(self, frame: int = 0) -> np.ndarray:
        """The RGB picture (uint8, HxWx3) carried by `frame`: what a perfect decoder shows."""
        return self._image_of(int(frame))

    def frame_index(self, t: float, ppm: float = 0.0) -> int:
        """Frame number being transmitted at time `t`."""
        return int(np.floor(t * (1.0 + ppm * 1e-6) / self.standard.frame_period))

    def mean_level(self, frame: int = 0) -> float:
        """Average composite level of a frame in IRE (what an AC-coupled modulator centres on)."""
        return float(self.frame_table(frame)[2])

    def render(self, t0: float, n: int, fs: float, ppm: float = 0.0) -> np.ndarray:
        """Composite waveform (float32, IRE): sample k is taken at t0 + k/fs.

        Time zero is the leading sync edge of line 1 of frame 0. `ppm` is the
        error of the source's clock relative to the sampling clock: line rate
        and subcarrier both scale by (1 + ppm*1e-6).
        """
        s = self.standard
        M, Mc = self.cols, self.ccols
        rate = 1.0 + ppm * 1e-6
        dt = rate / fs
        tt0 = t0 * rate
        Tf = s.frame_period
        out = np.empty(int(n), np.float32)
        k = 0
        n = int(n)
        while k < n:
            tk = tt0 + k * dt
            F = int(np.floor(tk / Tf))
            tau = tk - F * Tf
            if tau < 0.0:
                F -= 1
                tau += Tf
            m = min(n - k, max(1, int(np.ceil((Tf - tau) / dt))))
            ys, cx, _ = self.frame_table(F)
            a = np.arange(m, dtype=np.float64)
            pos = (tau + a * dt) * (s.fh * M)
            np.minimum(pos, s.lines * M + 0.999, out=pos)
            i = pos.astype(np.int64)
            fr = (pos - i).astype(np.float32)
            y0 = ys[i]
            y = y0 + fr * (ys[i + 1] - y0)
            if self.colour:
                pos *= (Mc / M)
                ic = pos.astype(np.int64)
                frc = (pos - ic).astype(np.float32)
                c0 = cx[ic]
                c = c0 + frc * (cx[ic + 1] - c0)
                ph = (s.fsc * tk) % 1.0 + a * (s.fsc * dt)
                sub = LUT_NEG[(ph * _LUT_N).astype(np.int64) & (_LUT_N - 1)]
                # (V + jU) * exp(-j wt)  ->  real part = U sin(wt) + V cos(wt)
                y += c.real * sub.real - c.imag * sub.imag
            out[k:k + m] = y
            k += m
        return out

    def frame_table(self, frame: int):
        """(luma+sync table, chroma table, mean level) for one frame, cached."""
        frame = int(frame)
        key = (self._key_of(frame), frame & 1 if self.standard.pal else 0)
        hit = self._cache.get(key)
        if hit is not None:
            self._cache.move_to_end(key)
            return hit
        tab = self._build(frame)
        self._cache[key] = tab
        while len(self._cache) > self._cache_frames:
            self._cache.popitem(last=False)
        return tab

    # -- internals ----------------------------------------------------------- #
    def _prep(self) -> None:
        s = self.standard
        W, Hh = s.active_size
        M, Mc = self.cols, self.ccols
        H = s.line_period
        t_act = s.t_active_end - s.t_active_start
        self._tmpl = _templates(s.name, M, Mc, self.edge)
        px_rate = W / t_act                                   # picture pixels per second

        # Horizontal resampling: FFT interpolation by R with the luminance
        # low-pass applied in the same step, then a linear pick of table columns.
        self._R = 4
        self._pad = 24
        Wp = W + 2 * self._pad
        f = np.fft.rfftfreq(Wp) * px_rate
        f1, f2 = 0.8 * self.luma_bw, 1.25 * self.luma_bw
        self._hl = np.where(f <= f1, 1.0, np.where(f >= f2, 0.0,
                            0.5 + 0.5 * np.cos(np.pi * (f - f1) / (f2 - f1)))).astype(np.float32)
        self._hc = np.exp(-0.5 * np.log(2.0) * (f / self.chroma_bw) ** 2).astype(np.float32)
        self._Wp = Wp

        def columns(m_cols, scale):
            x = (np.arange(m_cols, dtype=np.float64) / m_cols) * H
            c_lo = int(np.floor((s.t_active_start - 2 * self.edge) * s.fh * m_cols)) - 2
            c_hi = int(np.ceil((s.t_active_end + 2 * self.edge) * s.fh * m_cols)) + 3
            c_lo, c_hi = max(c_lo, 0), min(c_hi, m_cols)
            p = (x[c_lo:c_hi] - s.t_active_start) * px_rate - 0.5      # pixel-centre coordinate
            p = np.clip(p, 0.0, W - 1.0) * scale
            i0 = np.minimum(p.astype(np.int64), int((W - 1) * scale) - 1 if scale > 1 else W - 2)
            return c_lo, c_hi, i0, (p - i0).astype(np.float32)

        self._ycol = columns(M, self._R)
        self._ccol = columns(Mc, 1)

    def _resample_rows(self, a: np.ndarray, resp: np.ndarray, up: int) -> np.ndarray:
        """Band-limit the rows of `a` (H x W) and interpolate them by `up`."""
        pad = self._pad
        ap = np.pad(a, ((0, 0), (pad, pad)), mode="edge")
        # taper the padding so the periodic extension has no step
        ramp = (0.5 - 0.5 * np.cos(np.pi * (np.arange(pad) + 0.5) / pad)).astype(np.float32)
        mid = 0.5 * (ap[:, :1] + ap[:, -1:])
        ap[:, :pad] = mid + (ap[:, :pad] - mid) * ramp
        ap[:, -pad:] = mid + (ap[:, -pad:] - mid) * ramp[::-1]
        X = sfft.rfft(ap, axis=1, workers=4)
        X *= resp
        n_out = self._Wp * up
        y = sfft.irfft(X, n=n_out, axis=1, workers=4) * up
        return y[:, pad * up:(pad + a.shape[1]) * up]

    def _build(self, frame: int):
        s = self.standard
        L, M, Mc = s.lines, self.cols, self.ccols
        img = np.asarray(self._image_of(frame))
        par = frame & 1 if s.pal else 0
        base = self._base.get(par)
        if base is not None and base[0].shape == img.shape:
            # Animated sources change a few rows per frame: redo only those lines.
            rows = np.flatnonzero((img != base[0]).any(axis=(1, 2)))
            if len(rows) == 0:
                return base[1], base[2], base[3]
            if len(rows) <= 0.6 * img.shape[0]:
                ys, cx = base[1].copy(), base[2].copy()
                self._write_rows(ys, cx, img[rows], rows, frame)
                return ys, cx, base[3]

        ys = np.empty(L * M + 4, np.float32)
        ys[:L * M] = self._tmpl[0]
        cx = np.zeros(L * Mc + 4, np.complex64)
        if self.colour:
            gate = self._tmpl[3]
            c2 = cx[:L * Mc].reshape(L, Mc)
            bl = burst_lines(s)
            if s.pal:
                amp = self.chroma_gain * s.burst_ire / np.sqrt(2.0)
                c2[bl, :] = (self._vswitch(frame)[bl, None] * amp - 1j * amp) * gate[None, :]
            else:
                c2[bl, :] = (-1j * self.chroma_gain * s.burst_ire) * gate[None, :]
        self._write_rows(ys, cx, img, np.arange(img.shape[0]), frame)
        ys[L * M:] = ys[:4]
        cx[L * Mc:] = cx[:4]
        mean = float(ys[:L * M].mean())
        if base is None:
            self._base[par] = (img, ys, cx, mean)
        return ys, cx, mean

    def _vswitch(self, frame: int) -> np.ndarray:
        """PAL V-axis sign of every line of a frame (+1 on all lines for NTSC)."""
        s = self.standard
        if not s.pal:
            return np.ones(s.lines, np.float32)
        return np.where(((frame * s.lines + np.arange(s.lines)) & 1) == 0, 1.0, -1.0).astype(np.float32)

    def _write_rows(self, ys: np.ndarray, cx: np.ndarray, img_rows: np.ndarray,
                    rows: np.ndarray, frame: int) -> None:
        """Encode picture rows `rows` (uint8 RGB in `img_rows`) into the frame tables."""
        s = self.standard
        L, M, Mc = s.lines, self.cols, self.ccols
        ys_t, act, actc, gate, half, halfc = self._tmpl
        rgb = img_rows.astype(np.float32) * np.float32(1.0 / 255.0)
        r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
        yy = 0.299 * r + 0.587 * g + 0.114 * b
        gain = s.white_ire - s.setup_ire
        lines = np.where(rows % 2 == 0, s.first_line_f1 - 1 + rows // 2, s.first_line_f2 - 1 + rows // 2)
        # PAL line 623 is a half line: its picture ends before the mid-line equalising pulse
        is_half = s.pal & (lines == s.first_line_f2 - 1 + s.lines_per_field - 1)

        # luminance
        yu = self._resample_rows(yy, self._hl, self._R)
        c_lo, c_hi, i0, fr = self._ycol
        ycols = yu[:, i0] * (1.0 - fr) + yu[:, i0 + 1] * fr
        ycols = (s.setup_ire + gain * ycols)
        win = np.where(is_half[:, None], half[None, c_lo:c_hi], act[None, c_lo:c_hi])
        y2 = ys[:L * M].reshape(L, M)
        y2[lines, c_lo:c_hi] = ys_t.reshape(L, M)[lines, c_lo:c_hi] + ycols * win

        # chrominance: the table holds V + jU, with V already sign-switched for PAL
        if self.colour:
            uu = self._resample_rows(0.492111 * (b - yy), self._hc, 1)
            vv = self._resample_rows(0.877283 * (r - yy), self._hc, 1)
            cc_lo, cc_hi, j0, frc = self._ccol
            winc = (gain * self.chroma_gain) * np.where(is_half[:, None], halfc[None, cc_lo:cc_hi],
                                                        actc[None, cc_lo:cc_hi])
            ucols = (uu[:, j0] * (1.0 - frc) + uu[:, j0 + 1] * frc) * winc
            vcols = (vv[:, j0] * (1.0 - frc) + vv[:, j0 + 1] * frc) * winc
            vsw = self._vswitch(frame)[lines]
            c2 = cx[:L * Mc].reshape(L, Mc)
            c2[lines, cc_lo:cc_hi] = vcols * vsw[:, None] + 1j * ucols


def encode_composite(source="bars", standard="NTSC", fs: float = 20e6, n: Optional[int] = None,
                     frames: float = 1.0, t0: float = 0.0, colour: bool = True, ppm: float = 0.0,
                     **encoder_kwargs) -> np.ndarray:
    """One-call composite encoder: returns `n` samples (default: `frames` whole frames) in IRE."""
    enc = CompositeEncoder(standard, source, colour=colour, **encoder_kwargs)
    if n is None:
        n = int(round(frames * enc.standard.frame_period * fs))
    return enc.render(t0, n, fs, ppm=ppm)


def reference_picture(source="bars", standard="NTSC", frame: int = 0) -> np.ndarray:
    """RGB uint8 picture that `source` puts on the screen for `frame`."""
    image_of, _ = make_source(source, get_standard(standard).name)
    return image_of(int(frame))
