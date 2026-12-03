"""Horizontal and vertical sync recovery from the low-passed FM baseband.

The line clock of the camera is not locked to the receiver's sample clock and
single sync edges are noisy, so lines are never cut at individual pulses.
Instead every sync leading edge is placed on a half-line grid, a straight line
is fitted through all of them (the line period is very stable over one
capture), and a smoothed residual follows slow timing wander. Lines are then
read from the fitted timing, which gives sub-sample placement even when single
edges are corrupted.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np
from scipy.ndimage import median_filter, uniform_filter1d

from .standards import NTSC, PAL, Standard

# A capture is treated as video only above this fraction of line slots with a
# clean sync edge on the fitted grid.
MIN_H_LOCK = 0.55


@dataclass
class SyncResult:
    std: Standard
    polarity: int                 # +1: sync tips at the lowest frequency
    t0h: np.ndarray               # 0H (sync leading edge) of every line, in full-rate samples
    half_idx: np.ndarray          # half-line grid index of every line
    period: float                 # line period in full-rate samples
    h_lock: float                 # fraction of lines with a clean sync edge on the grid
    jitter_us: float              # rms of edge residuals about the fitted grid
    vsync: List[int] = field(default_factory=list)   # half-line indices of vertical sync starts
    field_len: int = 0            # half-lines per field
    v_lock: bool = False
    tip: float = 0.0              # sync tip level (Hz, sign-corrected, relative to Baseband.dc)
    blank: float = 0.0            # blanking level
    snr_db: float = 0.0           # (white - blank) over rms noise on the sync tips
    interlaced: bool = True

    @property
    def amp(self) -> float:
        return self.blank - self.tip

    @property
    def line_rate(self) -> float:
        return 0.0 if self.period <= 0 else self._fs / self.period

    _fs: float = 0.0


def _pulses(s: np.ndarray, thr: float, min_gap: float):
    """Leading (falling) and trailing (rising) threshold crossings of the
    below-threshold pulses in `s`, with sub-sample interpolation."""
    below = s < thr
    d = np.diff(below.view(np.int8))
    falls = np.flatnonzero(d == 1)
    rises = np.flatnonzero(d == -1)
    if len(falls) == 0 or len(rises) == 0:
        return np.empty(0), np.empty(0)
    if rises[0] < falls[0]:
        rises = rises[1:]
    n = min(len(falls), len(rises))
    falls, rises = falls[:n], rises[:n]
    if n == 0:
        return np.empty(0), np.empty(0)
    # Merge pulses separated by a gap shorter than min_gap (noise chatter).
    if n > 1:
        gap_ok = (falls[1:] - rises[:-1]) >= min_gap
        falls = falls[np.concatenate(([True], gap_ok))]
        rises = rises[np.concatenate((gap_ok, [True]))]
    sf0, sf1 = s[falls], s[falls + 1]
    ft = falls + (sf0 - thr) / np.maximum(sf0 - sf1, 1e-9)
    sr0, sr1 = s[rises], s[rises + 1]
    rt = rises + (thr - sr0) / np.maximum(sr1 - sr0, 1e-9)
    return ft.astype(np.float64), rt.astype(np.float64)


def _window_stats(csum: np.ndarray, csum2: Optional[np.ndarray], starts: np.ndarray, length: int):
    """Mean (and variance) of fixed-length windows via cumulative sums."""
    i0 = np.clip(np.rint(starts).astype(np.int64), 0, len(csum) - 1)
    i1 = np.clip(i0 + length, 0, len(csum) - 1)
    cnt = np.maximum(i1 - i0, 1)
    mean = (csum[i1] - csum[i0]) / cnt
    if csum2 is None:
        return mean, None
    var = np.maximum((csum2[i1] - csum2[i0]) / cnt - mean * mean, 0.0)
    return mean, var


def _analyze(s: np.ndarray, fs_s: float, decim: int, polarity: int,
             standard: Optional[Standard]) -> Optional[SyncResult]:
    n = len(s)
    if n < int(20 * fs_s / 15625.0):
        return None
    tip0, blank0 = np.percentile(s[::2], [3.5, 16.0])
    amp0 = float(blank0 - tip0)
    if not np.isfinite(amp0) or amp0 <= 0:
        return None
    thr = float(tip0 + 0.5 * amp0)

    falls, rises = _pulses(s, thr, 0.5e-6 * fs_s)
    if len(falls) < 20:
        return None
    width = (rises - falls) / fs_s
    edges = falls[(width > 3.2e-6) & (width < 6.6e-6)]      # horizontal-sync-like pulses
    if len(edges) < 20:
        return None

    # Line period from the spacing of consecutive sync pulses.
    diffs = np.diff(edges)
    t_lo = 0.985 * fs_s / NTSC.line_rate
    t_hi = 1.015 * fs_s / PAL.line_rate
    good = (diffs > t_lo) & (diffs < t_hi)
    expected_lines = n / (fs_s / 15700.0)
    if good.sum() < 0.3 * expected_lines:
        return None
    period = float(np.median(diffs[good]))
    rate = fs_s / period
    if standard is None:
        std = NTSC if abs(rate - NTSC.line_rate) < abs(rate - PAL.line_rate) else PAL
    else:
        std = standard
    if abs(rate - std.line_rate) / std.line_rate > 0.004:
        return None

    # Put every sync edge on the half-line grid and fit a straight line.
    i0 = int(np.argmax(good))
    a, b = float(edges[i0]), period / 2.0
    tol = 1.0e-6 * fs_s
    m = np.rint((edges - a) / b).astype(np.int64)
    inl = np.ones(len(edges), dtype=bool)
    for it in range(4):
        resid = edges - (a + b * m)
        par = np.bincount((m[np.abs(resid) < tol] & 1), minlength=2).argmax() if it else None
        inl = np.abs(resid) < tol
        if par is not None:
            inl &= (m & 1) == par
        if inl.sum() < 20:
            return None
        mm = m[inl].astype(np.float64)
        ee = edges[inl]
        mm_c = mm - mm.mean()
        den = float(np.dot(mm_c, mm_c))
        if den <= 0:
            return None
        b = float(np.dot(mm_c, ee - ee.mean()) / den)
        a = float(ee.mean() - b * mm.mean())
        m = np.rint((edges - a) / b).astype(np.int64)
        tol = max(0.3e-6 * fs_s, 1.0)
    resid = edges - (a + b * m)
    par = int(np.bincount((m[np.abs(resid) < tol] & 1), minlength=2).argmax())
    inl = (np.abs(resid) < tol) & ((m & 1) == par)

    # Line slots covered by the capture.
    m_min = int(np.ceil((0.0 - a) / b))
    m_max = int(np.floor((n - 1 - a) / b))
    first = m_min + ((par - m_min) & 1)
    m_lines = np.arange(first, m_max + 1, 2, dtype=np.int64)
    if len(m_lines) < 20:
        return None
    m_found, idx_found = np.unique(m[inl], return_index=True)
    r_found = resid[inl][idx_found]
    h_lock = len(m_found) / len(m_lines)
    jitter = float(np.sqrt(np.mean(r_found ** 2))) / fs_s * 1e6 if len(r_found) else 0.0

    # Slow timing wander: smoothed residual, interpolated over missing lines.
    r_lines = np.interp(m_lines, m_found, r_found)
    if len(r_lines) >= 9:
        r_lines = uniform_filter1d(median_filter(r_lines, size=5, mode="nearest"), size=9, mode="nearest")
    t0h_s = a + b * m_lines + r_lines            # in sync-band samples

    # Levels from the fitted timing.
    csum = np.concatenate(([0.0], np.cumsum(s, dtype=np.float64)))
    csum2 = np.concatenate(([0.0], np.cumsum(s.astype(np.float64) ** 2)))
    us = fs_s * 1e-6
    usable = (t0h_s > 0) & (t0h_s + 10.0 * us < n - 1)
    if usable.sum() < 10:
        return None
    tip_m, tip_v = _window_stats(csum, csum2, t0h_s[usable] + 1.2 * us, max(int(2.4 * us), 2))
    porch_m, _ = _window_stats(csum, None, t0h_s[usable] + std.porch_us[0] * us,
                               max(int((std.porch_us[1] - std.porch_us[0]) * us), 2))
    tip = float(np.median(tip_m))
    # Coarse blanking level. The back porch carries the colour burst, which a
    # distorted channel can rectify into a level shift, so it is not allowed to
    # move the estimate far from the histogram-based one; the picture stage
    # clamps on burst-free windows of the full-bandwidth signal.
    blank = float(np.median(porch_m))
    if abs(blank - blank0) > 0.35 * amp0:
        blank = float(blank0)
    amp = blank - tip
    if amp <= 0:
        return None
    sigma = float(np.sqrt(np.median(tip_v)))
    snr_db = 20.0 * np.log10(amp * std.white_over_sync / max(sigma, 1e-9))

    # Vertical sync: half-line slots that stay at sync level (broad pulses).
    thr2 = tip + 0.5 * amp
    cbelow = np.concatenate(([0], np.cumsum(s < thr2, dtype=np.int64)))
    m_all = np.arange(m_min, m_max, dtype=np.int64)
    r_all = np.interp(m_all, m_lines, r_lines)
    start = a + b * m_all + r_all
    w0 = np.clip(np.rint(start + 0.30 * b).astype(np.int64), 0, n)
    w1 = np.clip(np.rint(start + 0.80 * b).astype(np.int64), 0, n)
    frac = (cbelow[w1] - cbelow[w0]) / np.maximum(w1 - w0, 1)
    frac[(w1 - w0) < 0.4 * b] = 0.0
    vsync, field_len = _find_vsync(frac, m_all, std)
    interlaced = (field_len & 1) == 1

    res = SyncResult(std=std, polarity=polarity, t0h=t0h_s * decim, half_idx=m_lines,
                     period=2.0 * b * decim, h_lock=float(h_lock), jitter_us=jitter,
                     vsync=vsync, field_len=field_len, v_lock=len(vsync) > 0,
                     tip=tip, blank=blank, snr_db=float(snr_db), interlaced=interlaced)
    res._fs = fs_s * decim
    return res


def _find_vsync(frac: np.ndarray, m_all: np.ndarray, std: Standard):
    """Half-line indices where vertical sync (the first broad pulse) starts."""
    nb = std.n_broad
    nominal = std.lines_per_frame
    flags = frac > 0.6
    if not flags.any():
        return [], nominal
    d = np.diff(np.concatenate(([0], flags.view(np.int8), [0])))
    starts = np.flatnonzero(d == 1)
    ends = np.flatnonzero(d == -1)
    cands = []
    for s0, e0 in zip(starts, ends):
        length = e0 - s0
        if s0 == 0:                      # cut by the start of the capture: start unknown
            continue
        if length > nb + 1:
            continue
        at_end = e0 == len(flags)
        if length < nb - 1 and not (at_end and length >= 3):
            continue
        if length == nb - 1 and not at_end and frac[s0 - 1] > 0.35:
            s0 -= 1                      # first broad pulse was damaged
        score = float(frac[s0:e0].mean()) - 0.2 * abs(length - nb)
        cands.append((int(m_all[s0]), score))
    if not cands:
        return [], nominal
    pos = np.array([c[0] for c in cands])
    field_len = nominal
    if len(pos) >= 2:
        dd = np.diff(pos)
        if np.all(np.abs(dd - nominal) <= 2):
            vals, counts = np.unique(dd, return_counts=True)
            field_len = int(vals[counts.argmax()])
            if np.all(dd == field_len) or len(pos) == 2:
                return [int(p) for p in pos], field_len
        # Inconsistent spacing: trust the cleanest one and place the rest from it.
        anchor = cands[int(np.argmax([c[1] for c in cands]))][0]
        out = [anchor]
        k = anchor - field_len
        while k > m_all[0]:
            out.append(k)
            k -= field_len
        k = anchor + field_len
        while k < m_all[-1]:
            out.append(k)
            k += field_len
        return sorted(int(v) for v in out), field_len
    return [int(pos[0])], field_len


def analyze_sync(s: np.ndarray, fs_s: float, decim: int,
                 standard: Optional[Standard] = None,
                 polarity: Optional[int] = None) -> Optional[SyncResult]:
    """Recover line and field timing from the sync-band signal `s` (Hz).

    `s` is sampled at fs_s = fs/decim. Tries the given polarity, or both when
    it is unknown, and returns the better result (None if nothing sync-like).
    """
    order = [polarity] if polarity in (1, -1) else [1, -1]
    best = None
    for pol in order:
        res = _analyze(s if pol > 0 else -s, fs_s, decim, pol, standard)
        if res is None:
            continue
        if best is None or (res.h_lock + res.v_lock) > (best.h_lock + best.v_lock):
            best = res
        if res.h_lock >= 0.8 and res.v_lock:
            break
    return best
